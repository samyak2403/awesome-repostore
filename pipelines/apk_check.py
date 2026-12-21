"""
Static APK security & tracker checker for RepoStore (inspired by IzzyOnDroid's apkcheck).

Performs pure-Python checks on downloaded `.apk` files without external binaries:
  - Validates ZIP structure and presence of `AndroidManifest.xml`
  - Verifies APK signing (JAR v1 `META-INF/*.RSA|.DSA|.EC` and/or APK Sig Block v2+)
  - Computes SHA-256 digest
  - Scans `classes*.dex` for known Advertisement, Mobile Analytics, and Payment SDKs
  - Optionally queries VirusTotal API v3 by SHA-256 when `VT_API_KEY` is set
"""

import asyncio
import hashlib
import io
import json
import os
import re
import struct
import zipfile
from datetime import datetime, timezone
from typing import Optional

import aiohttp

APK_SIG_BLOCK_MAGIC = b"APK Sig Block 42"
MAX_APK_SCAN_BYTES = 150 * 1024 * 1024  # 150 MB safety cap
DEFAULT_SCAN_LIMIT = int(os.environ.get("APK_CHECK_LIMIT", "60"))
DOWNLOAD_CONCURRENCY = 6
DOWNLOAD_TOTAL_TIMEOUT_S = 180
DOWNLOAD_SOCK_READ_S = 30

# Curated DEX class-descriptor prefixes grouped by IzzyOnDroid apkcheck categories.
SDK_SIGNATURES: dict[str, tuple[tuple[bytes, str], ...]] = {
    "Advertisement": (
        (b"Lcom/google/android/gms/ads/", "Google AdMob"),
        (b"Lcom/facebook/ads/", "Meta Audience Network"),
        (b"Lcom/unity3d/ads/", "Unity Ads"),
        (b"Lcom/applovin/", "AppLovin"),
        (b"Lcom/ironsource/", "ironSource"),
        (b"Lcom/startapp/", "Start.io"),
        (b"Lcom/vungle/", "Vungle"),
        (b"Lcom/chartboost/", "Chartboost"),
        (b"Lcom/inmobi/", "InMobi"),
        (b"Lcom/mbridge/", "Mintegral"),
        (b"Lcom/bytedance/sdk/openadsdk/", "Pangle"),
    ),
    "Mobile Analytics": (
        (b"Lcom/google/firebase/analytics/", "Firebase Analytics"),
        (b"Lcom/google/android/gms/analytics/", "Google Analytics"),
        (b"Lcom/google/firebase/crashlytics/", "Firebase Crashlytics"),
        (b"Lio/sentry/", "Sentry"),
        (b"Lcom/adjust/sdk/", "Adjust"),
        (b"Lcom/appsflyer/", "AppsFlyer"),
        (b"Lcom/amplitude/", "Amplitude"),
        (b"Lcom/mixpanel/", "Mixpanel"),
        (b"Lcom/flurry/", "Flurry"),
        (b"Lcom/onesignal/", "OneSignal"),
        (b"Lcom/bugsnag/", "Bugsnag"),
        (b"Lly/count/android/", "Countly"),
        (b"Lorg/matomo/", "Matomo"),
        (b"Lcom/microsoft/appcenter/", "AppCenter"),
        (b"Lcom/umeng/", "Umeng"),
        (b"Lcom/tencent/bugly/", "Tencent Bugly"),
    ),
    "Payment": (
        (b"Lcom/android/billingclient/", "Google Play Billing"),
        (b"Lcom/stripe/android/", "Stripe"),
        (b"Lcom/revenuecat/purchases/", "RevenueCat"),
        (b"Lcom/paypal/", "PayPal"),
        (b"Lcom/braintreepayments/", "Braintree"),
        (b"Lcom/razorpay/", "Razorpay"),
    ),
}

_DEX_ENTRY_RE = re.compile(r"^classes\d*\.dex$")
_V1_CERT_RE = re.compile(r"^META-INF/[^/]+\.(RSA|DSA|EC)$", re.IGNORECASE)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _has_apk_sig_block_v2(data: bytes) -> bool:
    """Detect APK Signature Scheme v2/v3 block immediately before the ZIP Central Directory."""
    eocd_idx = data.rfind(b"PK\x05\x06")
    if eocd_idx == -1 or eocd_idx + 22 > len(data):
        return False
    cd_offset = struct.unpack_from("<I", data, eocd_idx + 16)[0]
    if cd_offset < 24 or cd_offset > eocd_idx:
        return False
    return data[cd_offset - 16 : cd_offset] == APK_SIG_BLOCK_MAGIC


def inspect_apk_bytes(data: bytes) -> dict:
    """
    Analyze raw `.apk` bytes for structural validity, signature schemes, SHA-256,
    and embedded Ad/Analytics/Payment SDKs.
    """
    sha256 = hashlib.sha256(data).hexdigest()
    result = {
        "valid": False,
        "signed": False,
        "signatureSchemes": [],
        "sha256": sha256,
        "adModules": [],
        "analyticsModules": [],
        "paymentModules": [],
        "trackerCount": 0,
        "reason": None,
    }

    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        result["reason"] = "invalid_zip"
        return result

    with zf:
        names = set(zf.namelist())
        if "AndroidManifest.xml" not in names:
            result["reason"] = "missing_manifest"
            return result
        result["valid"] = True

        schemes: list[str] = []
        if "META-INF/MANIFEST.MF" in names and any(_V1_CERT_RE.match(n) for n in names):
            schemes.append("v1")
        if _has_apk_sig_block_v2(data):
            schemes.append("v2+")
        result["signatureSchemes"] = schemes
        result["signed"] = bool(schemes)
        if not schemes:
            result["reason"] = "unsigned_apk"

        found: dict[str, set[str]] = {k: set() for k in SDK_SIGNATURES}
        for name in names:
            if not _DEX_ENTRY_RE.match(name):
                continue
            try:
                dex_bytes = zf.read(name)
            except Exception:
                continue
            for category, patterns in SDK_SIGNATURES.items():
                for prefix, label in patterns:
                    if prefix in dex_bytes:
                        found[category].add(label)

    result["adModules"] = sorted(found["Advertisement"])
    result["analyticsModules"] = sorted(found["Mobile Analytics"])
    result["paymentModules"] = sorted(found["Payment"])
    result["trackerCount"] = len(result["adModules"]) + len(result["analyticsModules"])
    return result


async def lookup_virustotal(
    session: aiohttp.ClientSession,
    sha256: str,
    api_key: str,
) -> tuple[Optional[int], Optional[str]]:
    """Look up an APK's SHA-256 on VirusTotal v3; returns `(positives, permalink)`."""
    if not api_key:
        return None, None
    url = f"https://www.virustotal.com/api/v3/files/{sha256}"
    try:
        async with session.get(url, headers={"x-apikey": api_key}) as resp:
            if resp.status != 200:
                return None, None
            body = await resp.json()
            stats = body.get("data", {}).get("attributes", {}).get("last_analysis_stats", {})
            detected = int(stats.get("malicious", 0)) + int(stats.get("suspicious", 0))
            return detected, f"https://www.virustotal.com/gui/file/{sha256}"
    except Exception:
        return None, None


async def scan_apk_url(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    apk_url: str,
    vt_api_key: str = "",
) -> Optional[dict]:
    """Download and analyze an APK URL; returns None if skipped (oversized or network error)."""
    async with sem:
        try:
            async with session.get(apk_url, allow_redirects=True) as resp:
                if resp.status != 200:
                    return None
                content_len = resp.content_length
                if content_len and content_len > MAX_APK_SCAN_BYTES:
                    return None
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.content.iter_chunked(65536):
                    total += len(chunk)
                    if total > MAX_APK_SCAN_BYTES:
                        return None
                    chunks.append(chunk)
                data = b"".join(chunks)
        except Exception:
            return None

    report = inspect_apk_bytes(data)
    vt_detected, vt_link = await lookup_virustotal(session, report["sha256"], vt_api_key)
    verified = bool(report["valid"] and report["signed"] and (vt_detected is None or vt_detected == 0))
    reason = report["reason"]
    if vt_detected and vt_detected > 0:
        reason = f"virustotal_detected:{vt_detected}"

    return {
        "status": "verified" if verified else "rejected",
        "verified": verified,
        "signed": report["signed"],
        "signatureSchemes": report["signatureSchemes"],
        "sha256": report["sha256"],
        "adModules": report["adModules"],
        "analyticsModules": report["analyticsModules"],
        "paymentModules": report["paymentModules"],
        "trackerCount": report["trackerCount"],
        "vtDetected": vt_detected,
        "vtPermalink": vt_link,
        "reason": reason,
        "checkedAt": _utcnow_iso(),
    }


def _pending_security(size: int = 0) -> dict:
    oversize = bool(size and size > MAX_APK_SCAN_BYTES)
    return {
        "status": "skipped_oversize" if oversize else "pending",
        "verified": None,
        "signed": None,
        "signatureSchemes": [],
        "sha256": None,
        "adModules": [],
        "analyticsModules": [],
        "paymentModules": [],
        "trackerCount": 0,
        "vtDetected": None,
        "vtPermalink": None,
        "reason": "exceeds_size_cap" if oversize else None,
        "checkedAt": None,
    }


def load_security_cache(catalog_dir: str) -> dict[str, dict]:
    """Collect previously computed `apkSecurity` records keyed by `apkUrl`."""
    cache: dict[str, dict] = {}
    candidates = [
        os.path.join(catalog_dir, "categories", "all.json"),
        os.path.join(catalog_dir, "trending.json"),
        os.path.join(catalog_dir, "new-releases.json"),
        os.path.join(catalog_dir, "most-popular.json"),
    ]
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                repos = json.load(f).get("repositories", [])
        except Exception:
            continue
        for repo in repos:
            apk_url = (repo.get("androidApk") or {}).get("apkUrl")
            sec = repo.get("apkSecurity")
            if apk_url and isinstance(sec, dict) and sec.get("verified") is not None:
                if "status" not in sec:
                    sec = {"status": "verified" if sec["verified"] else "rejected", **sec}
                cache.setdefault(apk_url, sec)
    return cache


async def enrich_catalog_security(
    catalog_dir: str,
    prior_cache: Optional[dict[str, dict]] = None,
    scan_limit: int = DEFAULT_SCAN_LIMIT,
) -> tuple[int, int, int]:
    """
    Incrementally verify `.apk` security on catalog files and drop failed APKs.

    Returns `(scanned_now, cached_reused, rejected_count)`.
    """
    cache = dict(prior_cache or {})
    cache.update(load_security_cache(catalog_dir))

    loaded: dict[str, dict] = {}
    pending_items: list[tuple[int, str]] = []
    seen_urls: set[str] = set()

    for filename in ("trending.json", "new-releases.json", "most-popular.json"):
        path = os.path.join(catalog_dir, filename)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        loaded[path] = data
        for repo in data.get("repositories", []):
            apk = repo.get("androidApk") or {}
            apk_url = apk.get("apkUrl")
            size = apk.get("size") or 0
            if not apk_url or apk_url in cache or apk_url in seen_urls:
                continue
            if size and size > MAX_APK_SCAN_BYTES:
                continue
            seen_urls.add(apk_url)
            pending_items.append((size if size > 0 else MAX_APK_SCAN_BYTES, apk_url))

    pending_items.sort(key=lambda item: item[0])
    pending_urls = [url for _, url in pending_items]
    to_scan = [] if scan_limit == 0 else (pending_urls if scan_limit < 0 else pending_urls[:scan_limit])
    scanned_now = 0
    vt_api_key = os.environ.get("VT_API_KEY", "").strip()

    if to_scan:
        sem = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)
        timeout = aiohttp.ClientTimeout(total=DOWNLOAD_TOTAL_TIMEOUT_S, sock_read=DOWNLOAD_SOCK_READ_S)
        headers = {"User-Agent": "awesome-repostore-apk-check/1.0"}
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            for i in range(0, len(to_scan), 20):
                batch = to_scan[i : i + 20]
                results = await asyncio.gather(*(scan_apk_url(session, sem, u, vt_api_key) for u in batch))
                for url, sec in zip(batch, results):
                    if sec is not None:
                        cache[url] = sec
                        scanned_now += 1

    reused_urls: set[str] = set()
    newly_scanned_urls = set(to_scan) & set(cache)
    rejected_repos: set[str] = set()

    for path, data in loaded.items():
        kept: list[dict] = []
        for repo in data.get("repositories", []):
            apk = repo.get("androidApk") or {}
            apk_url = apk.get("apkUrl")
            sec = cache.get(apk_url) if apk_url else None
            if sec is not None:
                if sec.get("verified") is False:
                    rejected_repos.add(repo.get("fullName", apk_url or ""))
                    continue
                repo["apkSecurity"] = sec
                if apk_url not in newly_scanned_urls:
                    reused_urls.add(apk_url)
            else:
                repo["apkSecurity"] = _pending_security(apk.get("size") or 0)
            kept.append(repo)
        data["repositories"] = kept
        data["totalCount"] = len(kept)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    return scanned_now, len(reused_urls), len(rejected_repos)


if __name__ == "__main__":
    from categories import build_categories_catalog

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cat_dir = os.path.join(root, "catalog")
    scanned, reused, rejected = asyncio.run(enrich_catalog_security(cat_dir))
    build_categories_catalog(cat_dir)
    print(f"APK security check: scanned={scanned}, cached={reused}, excluded={rejected}")
