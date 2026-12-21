"""Offline unit and smoke tests for RepoStore Android catalog pipeline."""

import asyncio
import io
import json
import struct
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import aiohttp
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipelines"))

import apk_check  # noqa: E402
import categories  # noqa: E402
import icon_resolver  # noqa: E402
import sync_catalog  # noqa: E402
import verify_releases  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_repo(full_name: str = "octo/droid", stars: int = 9000, topics=None, desc: str = "Android app") -> dict:
    owner, name = full_name.split("/", 1)
    return {
        "id": 101,
        "name": name,
        "full_name": full_name,
        "owner": {"login": owner, "avatar_url": "https://example.test/avatar.png"},
        "description": desc,
        "default_branch": "main",
        "html_url": f"https://github.com/{full_name}",
        "stargazers_count": stars,
        "forks_count": 42,
        "language": "Kotlin",
        "topics": topics if topics is not None else ["android", "kotlin"],
        "releases_url": f"https://api.github.com/repos/{full_name}/releases{{/id}}",
        "updated_at": _iso(NOW),
        "created_at": _iso(NOW - timedelta(days=400)),
        "pushed_at": _iso(NOW),
        "open_issues_count": 3,
        "archived": False,
    }


def test_is_android_apk_excludes_alpine_and_non_apk():
    assert sync_catalog.is_android_apk("app-release.apk") is True
    assert sync_catalog.is_android_apk("app-arm64-v8a.apk") is True
    assert sync_catalog.is_android_apk("tool_linux_amd64.apk") is False
    assert sync_catalog.is_android_apk("tool_amd64.apk") is False
    assert sync_catalog.is_android_apk("tool_386.apk") is False
    assert sync_catalog.is_android_apk("app-release.aab") is False
    assert sync_catalog.is_android_apk("setup.exe") is False


def test_select_android_apk_prefers_universal_release():
    assets = [
        {"name": "app-debug.apk", "browser_download_url": "https://example.test/debug.apk", "size": 100},
        {"name": "app-arm64-v8a.apk", "browser_download_url": "https://example.test/arm64.apk", "size": 200},
        {"name": "app-universal.apk", "browser_download_url": "https://example.test/universal.apk", "size": 300},
    ]
    picked = sync_catalog.select_android_apk(assets)
    assert picked is not None
    assert picked["name"] == "app-universal.apk"


def test_find_latest_android_release_handles_split_and_stale_releases():
    # Newest release is desktop-only; Android APK is 10 days older -> still valid
    releases = [
        {
            "tag_name": "v2.1.0-desktop",
            "draft": False,
            "prerelease": False,
            "published_at": _iso(NOW - timedelta(days=1)),
            "assets": [{"name": "app.dmg", "browser_download_url": "https://example.test/app.dmg", "size": 500}],
        },
        {
            "tag_name": "v2.0.0-android",
            "draft": False,
            "prerelease": False,
            "published_at": _iso(NOW - timedelta(days=11)),
            "assets": [
                {"name": "app.apk", "browser_download_url": "https://example.test/app.apk", "size": 12345},
            ],
        },
    ]
    found = sync_catalog.find_latest_android_release(releases)
    assert found is not None
    rel, asset = found
    assert rel["tag_name"] == "v2.0.0-android"
    assert asset["size"] == 12345

    # Android APK older than STALE_PLATFORM_DAYS (365) -> dropped
    stale = [
        releases[0],
        {
            "tag_name": "v1.0.0-android",
            "draft": False,
            "prerelease": False,
            "published_at": _iso(NOW - timedelta(days=400)),
            "assets": [{"name": "old.apk", "browser_download_url": "https://example.test/old.apk", "size": 100}],
        },
    ]
    assert sync_catalog.find_latest_android_release(stale) is None


def test_save_guard_preserves_existing_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(sync_catalog, "CATALOG_DIR", str(tmp_path))
    existing_repos = [{"id": i} for i in range(35)]
    sync_catalog.save_data("trending", existing_repos, _iso(NOW))

    # Empty result must not overwrite
    sync_catalog._save_with_guard("trending", [], _iso(NOW))
    with open(tmp_path / "trending.json", encoding="utf-8") as f:
        assert json.load(f)["totalCount"] == 35

    # Poor result (<30) must not overwrite a healthy (>=30) cache
    sync_catalog._save_with_guard("trending", [{"id": 999}], _iso(NOW))
    with open(tmp_path / "trending.json", encoding="utf-8") as f:
        assert json.load(f)["totalCount"] == 35


class _FakeAiohttpResponse:
    status = 200
    headers = {"X-RateLimit-Remaining": "4500", "X-RateLimit-Reset": "0"}

    def __init__(self, url: str):
        self.url = url

    async def json(self):
        if "/search/" in self.url:
            return {
                "total_count": 2,
                "items": [
                    _make_repo("octo/droid", stars=9000),
                    _make_repo("bad/nsfw-app", stars=9999, topics=["android", "nsfw"]),
                ],
            }
        if self.url.endswith("/rate_limit"):
            return {"resources": {"core": {"remaining": 5000, "limit": 5000}, "search": {"remaining": 30, "limit": 30}}}
        if self.url.endswith("/user"):
            return {"login": "octo"}
        if "/releases" in self.url:
            return [
                {
                    "tag_name": "v2.0.0",
                    "draft": False,
                    "prerelease": False,
                    "published_at": _iso(NOW - timedelta(days=2)),
                    "assets": [
                        {
                            "name": "droid-universal.apk",
                            "browser_download_url": "https://github.com/octo/droid/releases/download/v2.0.0/droid-universal.apk",
                            "size": 24680,
                            "download_count": 150,
                        }
                    ],
                },
                {
                    "tag_name": "v1.0.0",
                    "draft": False,
                    "prerelease": False,
                    "published_at": _iso(NOW - timedelta(days=100)),
                    "assets": [
                        {
                            "name": "droid_linux_amd64.apk",
                            "browser_download_url": "https://example.test/alpine.apk",
                            "size": 999,
                            "download_count": 5,
                        }
                    ],
                },
            ]
        raise AssertionError(f"Unexpected URL: {self.url}")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeRequestsResponse:
    status_code = 200

    def json(self):
        return [
            {
                "tag_name": "v2.0.0",
                "draft": False,
                "prerelease": False,
                "published_at": _iso(NOW - timedelta(days=2)),
                "assets": [
                    {
                        "name": "droid-universal.apk",
                        "browser_download_url": "https://github.com/octo/droid/releases/download/v2.0.0/droid-universal.apk",
                        "size": 24680,
                    }
                ],
            }
        ]


class _FakeHeadResponse:
    def __init__(self, status: int):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeStreamContent:
    def __init__(self, payload: bytes):
        self._payload = payload

    async def iter_chunked(self, size: int):
        for i in range(0, len(self._payload), size):
            yield self._payload[i : i + size]


class _FakeApkResponse:
    status = 200

    def __init__(self, payload: bytes):
        self.content_length = len(payload)
        self.content = _FakeStreamContent(payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _build_test_apk(
    signed_v1: bool = True,
    signed_v2: bool = False,
    manifest: bool = True,
    dex_bytes: bytes = b"dex\n035\x00",
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if manifest:
            zf.writestr("AndroidManifest.xml", b"<manifest/>")
        zf.writestr("classes.dex", dex_bytes)
        if signed_v1:
            zf.writestr("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\r\n")
            zf.writestr("META-INF/CERT.RSA", b"dummy-sig")
    raw = buf.getvalue()
    if not signed_v2:
        return raw
    # Splice an APK Sig Block 42 right before the Central Directory and update EOCD offset.
    eocd_idx = raw.rfind(b"PK\x05\x06")
    cd_offset = struct.unpack_from("<I", raw, eocd_idx + 16)[0]
    sig_block = b"\x00" * 16 + apk_check.APK_SIG_BLOCK_MAGIC
    patched = bytearray(raw[:cd_offset] + sig_block + raw[cd_offset:])
    new_eocd = patched.rfind(b"PK\x05\x06")
    struct.pack_into("<I", patched, new_eocd + 16, cd_offset + len(sig_block))
    return bytes(patched)


def test_offline_end_to_end_pipeline_and_verify(tmp_path, monkeypatch):
    catalog_dir = tmp_path / "catalog"
    monkeypatch.setattr(sync_catalog, "CATALOG_DIR", str(catalog_dir))
    monkeypatch.setattr(sync_catalog, "SEARCH_RATE_LIMIT", 10_000)
    monkeypatch.setenv("GITHUB_TOKEN", "dummy-token")
    monkeypatch.setenv("FORCE_REFRESH", "true")

    expected_icon = "https://raw.githubusercontent.com/octo/droid/main/fastlane/metadata/android/en-US/images/icon.png"
    apk_payload = _build_test_apk(signed_v1=True, dex_bytes=b"Lcom/google/firebase/analytics/Tracker;")

    def fake_session_get(self, url, params=None, allow_redirects=True):
        if url.endswith(".apk"):
            return _FakeApkResponse(apk_payload)
        return _FakeAiohttpResponse(url)

    def fake_session_head(self, url, allow_redirects=True):
        return _FakeHeadResponse(200 if url == expected_icon else 404)

    with (
        mock.patch.object(aiohttp.ClientSession, "get", fake_session_get),
        mock.patch.object(aiohttp.ClientSession, "head", fake_session_head),
    ):
        asyncio.run(sync_catalog.main())

    expected_files = [
        catalog_dir / "trending.json",
        catalog_dir / "new-releases.json",
        catalog_dir / "most-popular.json",
        *(catalog_dir / "categories" / f"{slug}.json" for slug, _, _, _ in categories.ANDROID_CATEGORIES),
    ]
    for path in expected_files:
        assert path.exists(), f"Missing output file: {path}"

    trending = json.loads((catalog_dir / "trending.json").read_text(encoding="utf-8"))
    assert trending["category"] == "trending"
    assert trending["platform"] == "android"
    assert trending["totalCount"] == 1
    repo = trending["repositories"][0]
    assert "trending" in repo["categories"]
    assert "new-releases" in repo["categories"]
    assert (catalog_dir / "categories" / "new-releases.json").exists()
    assert repo["iconUrl"] == expected_icon
    assert repo["apkSecurity"]["verified"] is True
    assert repo["apkSecurity"]["signed"] is True
    assert repo["apkSecurity"]["analyticsModules"] == ["Firebase Analytics"]
    all_cat = json.loads((catalog_dir / "categories" / "all.json").read_text(encoding="utf-8"))
    assert all_cat["totalCount"] == 1
    assert all_cat["stringKey"] == "cat_name_all"
    assert repo["fullName"] == "octo/droid"
    assert repo["hasInstallersAndroid"] is True
    assert repo["platformReleases"]["android"]["tag"] == "v2.0.0"
    assert repo["androidApk"] == {
        "tag": "v2.0.0",
        "fileName": "droid-universal.apk",
        "apkUrl": "https://github.com/octo/droid/releases/download/v2.0.0/droid-universal.apk",
        "size": 24680,
        "publishedAt": _iso(NOW - timedelta(days=2)),
    }
    assert repo["downloadCount"] == 155

    # Verify release date validator passes on the generated new-releases.json
    monkeypatch.setattr(verify_releases, "CATALOG_FILE", catalog_dir / "new-releases.json")
    with mock.patch.object(requests, "get", lambda *a, **kw: _FakeRequestsResponse()):
        assert verify_releases.main() == 0


def test_classify_repo_respects_word_boundaries():
    email_repo = {"name": "FairEmail", "description": "Fully featured email client", "topics": ["android", "email"]}
    cats = categories.classify_repo(email_repo, is_trending=False)
    assert "email" in cats
    assert "ai-chat" not in cats
    assert "trending" not in cats

    vpn_repo = {"name": "TunnelApp", "description": "WireGuard VPN client", "topics": ["wireguard"]}
    vpn_cats = categories.classify_repo(vpn_repo, is_trending=True)
    assert "vpn" in vpn_cats
    assert "trending" in vpn_cats


def test_icon_resolver_ecosystem_priority_and_paths():
    flutter_urls = icon_resolver.build_candidate_urls("octo", "my-app", "main", "Dart")
    android_urls = icon_resolver.build_candidate_urls("octo", "my-app", "main", "Kotlin")
    dotnet_urls = icon_resolver.build_candidate_urls("octo", "my-app", "main", "C#")

    # Store metadata always comes first
    assert flutter_urls[0].endswith("/fastlane/metadata/android/en-US/images/icon.png")
    assert android_urls[0] == flutter_urls[0]
    assert dotnet_urls[0] == flutter_urls[0]

    # Ecosystem-specific ordering after metadataPaths
    first_cross = "https://raw.githubusercontent.com/octo/my-app/main/android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.webp"
    first_native = "https://raw.githubusercontent.com/octo/my-app/main/app/src/main/res/mipmap-xxxhdpi/ic_launcher.webp"
    first_dotnet = "https://raw.githubusercontent.com/octo/my-app/main/Platforms/Android/Resources/mipmap-xxxhdpi/appicon.png"
    assert flutter_urls.index(first_cross) < flutter_urls.index(first_native)
    assert android_urls.index(first_native) < android_urls.index(first_cross)
    assert dotnet_urls.index(first_dotnet) < dotnet_urls.index(first_native)

    # Dynamic paths use clean repo name
    assert any(u.endswith("/my-app-android/src/main/res/mipmap-xxxhdpi/ic_launcher.png") for u in android_urls)


def test_topic_queries_avoid_broken_or_syntax_and_load_seeds():
    specs = sync_catalog._build_topic_specs("stars:>100 archived:false", ["android", "android-app"])
    assert len(specs) == 2
    assert specs[0]["query"] == "stars:>100 archived:false topic:android"
    assert specs[1]["query"] == "stars:>100 archived:false topic:android-app"
    assert all(" OR " not in s["query"] for s in specs)

    seed_specs = sync_catalog._build_seed_specs()
    assert any(s["query"].startswith("user:samyak2403 ") for s in seed_specs)


def test_classify_iptv_repo():
    iptv_repo = {
        "name": "IPTVMine-Pro",
        "description": "Ad-free M3U8 live TV streaming app",
        "topics": ["m3u8", "m3u8-player", "online-streaming", "video-player"],
    }
    cats = categories.classify_repo(iptv_repo)
    assert "video-players" in cats
    assert "online-media-player" in cats
    assert "streaming-app" in cats
    assert "local-media-player" not in cats


def test_classify_avoids_distribution_and_generic_false_positives():
    reader = {
        "name": "Liseur",
        "description": "Open-source EPUB reader on your phone without root",
        "topics": ["android", "epub", "fdroid", "f-droid", "obtainium"],
    }
    cats = categories.classify_repo(reader)
    assert "ebook-reader" in cats
    assert "app-store-updater" not in cats
    assert "phone-sms" not in cats
    assert "system" not in cats


def test_games_category_excludes_terminal_emulators_and_engines():
    termux = {"name": "termux-app", "description": "Termux - a terminal emulator application", "topics": ["terminal"]}
    godot = {"name": "godot", "description": "Godot Engine - Multi-platform 2D and 3D game engine", "topics": ["godot"]}
    lemuroid = {"name": "Lemuroid", "description": "All in one emulator on Android!", "topics": ["android"]}
    assert "games" not in categories.classify_repo(termux)
    assert "games" not in categories.classify_repo(godot)
    assert "development" in categories.classify_repo(godot)
    assert "games" in categories.classify_repo(lemuroid)


def test_clock_category_excludes_glucose_and_campus_false_positives():
    wrist = {"name": "LibreWrist", "description": "Samsung Health glucose monitor", "topics": ["alarm", "health"]}
    campus = {"name": "UPCPocket", "description": "Campus tool", "topics": ["android", "pomodoro"]}
    chrono = {"name": "chrono", "description": "Modern clock, alarms, timer and stopwatch", "topics": ["clock"]}
    tomato = {"name": "Tomato", "description": "Pomodoro timer for Android", "topics": ["pomodoro-timer"]}
    assert "clock" not in categories.classify_repo(wrist)
    assert "clock" not in categories.classify_repo(campus)
    assert "clock" in categories.classify_repo(chrono)
    assert "clock" in categories.classify_repo(tomato)


def test_niche_categories_match_flashlight_habit_podcast_wallpaper():
    assert "flashlight" in categories.classify_repo({"name": "FlashDim", "description": "Flashlight app", "topics": ["android"]})
    assert "habit-tracker" in categories.classify_repo({"name": "Grit", "description": "Tracker", "topics": ["habit-tracking"]})
    assert "podcast" in categories.classify_repo({"name": "AntennaPod", "description": "Manager", "topics": ["podcast-manager"]})
    assert "wallpaper" in categories.classify_repo({"name": "Doodle", "description": "App", "topics": ["livewallpaper"]})
    assert "battery" not in categories.classify_repo({"name": "LibrePods", "description": "AirPods", "topics": ["airpods", "battery-monitor"]})
    assert "battery" in categories.classify_repo({"name": "Amply", "description": "Control charging limits", "topics": ["battery"]})
    assert "forum" not in categories.classify_repo({"name": "Aura", "description": "Zedge alternative with YouTube and Reddit integration", "topics": ["wallpaper"]})
    assert "forum" in categories.classify_repo({"name": "Hacki", "description": "A customizable Hacker News client", "topics": ["android"]})
    assert "forum" in categories.classify_repo({"name": "subshell", "description": "subshell for Reddit: an Android Reddit client", "topics": ["android"]})
    assert "inventory" not in categories.classify_repo({"name": "BinaryEye", "description": "Yet another barcode scanner", "topics": ["android"]})
    assert "inventory" not in categories.classify_repo({"name": "YagniLauncher", "description": "Stock Android Launcher", "topics": ["launcher"]})
    assert "inventory" in categories.classify_repo({"name": "grocy-android", "description": "Companion app for Grocy", "topics": ["groceries"]})
    assert "inventory" in categories.classify_repo({"name": "EverShelf", "description": "Your pantry inventory app", "topics": ["inventory-management"]})
    assert "public-transport" in categories.classify_repo({"name": "OneBusAway", "description": "Official Android app", "topics": ["public-transportation"]})
    assert "public-transport" not in categories.classify_repo({"name": "TransitionPlayer", "description": "Window transition animation", "topics": ["android"]})
    assert "shopping-list" not in categories.classify_repo({"name": "woocommerce-android", "description": "WooCommerce Store & POS", "topics": ["woocommerce"]})
    assert "shopping-list" in categories.classify_repo({"name": "FastShopping", "description": "Simple shopping list app", "topics": ["shopping-list"]})
    assert "shopping-list" in categories.classify_repo({"name": "kitchenowl", "description": "Self-hosted grocery list and recipe manager", "topics": ["grocery-list"]})
    assert "translation-dictionary" not in categories.classify_repo({"name": "NewPipe", "description": "Streaming frontend", "topics": ["android", "translation"]})
    assert "translation-dictionary" not in categories.classify_repo({"name": "ShoppingList", "description": "Shopping list", "topics": ["i18n", "translation"]})
    assert "translation-dictionary" in categories.classify_repo({"name": "TranslateYou", "description": "Privacy focused translator app", "topics": ["android"]})
    assert "translation-dictionary" in categories.classify_repo({"name": "QuickDic", "description": "Offline dictionary app", "topics": ["dictionary"]})
    assert "voice-video-chat" not in categories.classify_repo({"name": "DD-Remote", "description": "Remote desktop", "topics": ["remote-desktop", "webrtc"]})
    assert "voice-video-chat" not in categories.classify_repo({"name": "JemRec", "description": "Call recorder", "topics": ["call-recorder", "voip"]})
    assert "voice-video-chat" in categories.classify_repo({"name": "talk-android", "description": "Video & audio calls through Nextcloud", "topics": ["android"]})
    assert "voice-video-chat" in categories.classify_repo({"name": "baresip-studio", "description": "SIP client", "topics": ["sip-client", "voip"]})
    assert "calculator" not in categories.classify_repo({"name": "bitscoper_cyberkit", "description": "Cyberkit", "topics": ["calculator", "cybersecurity"]})
    assert "calculator" not in categories.classify_repo({"name": "Calculator-Hide-Files", "description": "Vault", "topics": ["calculator", "file-vault"]})
    assert "calculator" in categories.classify_repo({"name": "OpenCalc", "description": "A simple calculator for Android", "topics": ["android-calculator"]})


def test_apk_check_verifies_signatures_and_detects_sdks():
    v1_apk = _build_test_apk(
        signed_v1=True,
        dex_bytes=b"Lcom/google/android/gms/ads/AdView;Lio/sentry/Sentry;Lcom/stripe/android/Payment;",
    )
    res_v1 = apk_check.inspect_apk_bytes(v1_apk)
    assert res_v1["valid"] is True
    assert res_v1["signed"] is True
    assert res_v1["signatureSchemes"] == ["v1"]
    assert res_v1["adModules"] == ["Google AdMob"]
    assert res_v1["analyticsModules"] == ["Sentry"]
    assert res_v1["paymentModules"] == ["Stripe"]
    assert res_v1["trackerCount"] == 2

    v2_apk = _build_test_apk(signed_v1=False, signed_v2=True)
    res_v2 = apk_check.inspect_apk_bytes(v2_apk)
    assert res_v2["valid"] is True
    assert res_v2["signed"] is True
    assert res_v2["signatureSchemes"] == ["v2+"]

    unsigned = apk_check.inspect_apk_bytes(_build_test_apk(signed_v1=False, signed_v2=False))
    assert unsigned["valid"] is True
    assert unsigned["signed"] is False
    assert unsigned["reason"] == "unsigned_apk"

    no_manifest = apk_check.inspect_apk_bytes(_build_test_apk(manifest=False))
    assert no_manifest["valid"] is False
    assert no_manifest["reason"] == "missing_manifest"

    bad_zip = apk_check.inspect_apk_bytes(b"not-a-zip")
    assert bad_zip["valid"] is False
    assert bad_zip["reason"] == "invalid_zip"


def test_enrich_catalog_security_drops_unsigned_and_reuses_cache(tmp_path):
    good_url = "https://example.test/good.apk"
    bad_url = "https://example.test/unsigned.apk"
    cached_url = "https://example.test/cached.apk"
    pending_url = "https://example.test/later.apk"
    oversize_url = "https://example.test/huge.apk"

    trending_file = tmp_path / "trending.json"
    trending_file.write_text(
        json.dumps(
            {
                "category": "trending",
                "platform": "android",
                "totalCount": 5,
                "repositories": [
                    {"fullName": "a/good", "androidApk": {"apkUrl": good_url, "size": 100}},
                    {"fullName": "b/unsigned", "androidApk": {"apkUrl": bad_url, "size": 200}},
                    {"fullName": "c/cached", "androidApk": {"apkUrl": cached_url, "size": 300}},
                    {
                        "fullName": "d/later",
                        "androidApk": {"apkUrl": pending_url, "size": 500},
                        "apkSecurity": {"status": "pending", "verified": None},
                    },
                    {"fullName": "e/huge", "androidApk": {"apkUrl": oversize_url, "size": apk_check.MAX_APK_SCAN_BYTES + 1}},
                ],
            }
        ),
        encoding="utf-8",
    )

    good_apk = _build_test_apk(signed_v1=True)
    bad_apk = _build_test_apk(signed_v1=False)
    downloaded_urls: list[str] = []

    def fake_get(self, url, allow_redirects=True):
        downloaded_urls.append(url)
        return _FakeApkResponse(good_apk if url == good_url else bad_apk)

    prior = {cached_url: {"status": "verified", "verified": True, "signed": True, "sha256": "abc", "trackerCount": 0}}
    with mock.patch.object(aiohttp.ClientSession, "get", fake_get):
        scanned, reused, rejected = asyncio.run(
            apk_check.enrich_catalog_security(str(tmp_path), prior_cache=prior, scan_limit=2)
        )

    assert scanned == 2
    assert reused == 1
    assert rejected == 1
    assert downloaded_urls == [good_url, bad_url]
    assert cached_url not in downloaded_urls

    out = json.loads(trending_file.read_text(encoding="utf-8"))
    assert [r["fullName"] for r in out["repositories"]] == ["a/good", "c/cached", "d/later", "e/huge"]
    assert out["repositories"][0]["apkSecurity"]["status"] == "verified"
    assert out["repositories"][2]["apkSecurity"]["status"] == "pending"
    assert out["repositories"][3]["apkSecurity"]["status"] == "skipped_oversize"
    assert out["totalCount"] == 4
