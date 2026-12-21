"""
Automated GitHub discovery pipeline for Android APK repositories (RepoStore).

Fetches and categorizes open-source Android apps that ship installable `.apk`
assets in stable GitHub Releases, writing flat JSON files under `catalog/`:
  - catalog/trending.json
  - catalog/new-releases.json
  - catalog/most-popular.json
  - catalog/categories/<slug>.json
"""

import asyncio
import collections
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import aiohttp
from apk_check import enrich_catalog_security, load_security_cache
from categories import build_categories_catalog
from icon_resolver import enrich_catalog_icons

_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')

# ─── Configuration ────────────────────────────────────────────────────────────

CATEGORY_TOKENS = {
    "trending": os.environ.get("GH_TOKEN_TRENDING"),
    "new-releases": os.environ.get("GH_TOKEN_NEW_RELEASES"),
    "most-popular": os.environ.get("GH_TOKEN_MOST_POPULAR"),
}

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
CATALOG_DIR = os.path.join(REPO_ROOT, "catalog")
SEEDS_FILE = os.path.join(SCRIPT_DIR, "seeds.json")
CACHE_VALIDITY_HOURS = 23

# Concurrency & rate-limit settings
MAX_CONCURRENT_REQUESTS = 25
MAX_SEARCH_CONCURRENT = 5
RELEASE_CHECK_BATCH = 40
REQUEST_TIMEOUT = 20
MAX_RETRIES = 3
MAX_RELEASE_PAGES = 3
RATE_LIMIT_FLOOR = 50
SEARCH_RATE_LIMIT = 28  # GitHub allows 30/min; keep 2-call buffer
SEARCH_RATE_WINDOW = 60
STALE_PLATFORM_DAYS = 365
NEW_RELEASE_MAX_DAYS = 14
MOST_POPULAR_MIN_STARS = 5000

BLOCKED_TOPICS = {
    "nsfw", "porn", "pornography", "hentai", "e-hentai", "ehentai",
    "adult", "adult-content", "xxx", "erotic", "erotica", "sex",
    "nude", "nudes", "nudity", "lewd", "r18", "r-18",
    "rule34", "rule-34", "booru", "gelbooru", "danbooru",
    "nhentai", "hanime", "ecchi", "yaoi", "yuri", "doujin", "doujinshi",
    "onlyfans", "fansly", "chaturbate", "xvideos", "pornhub",
    "xhamster", "xnxx", "redtube", "cam-girl", "camgirl",
    "fetish", "bdsm", "harem", "waifu", "18+",
}

ANDROID_TOPICS = ["android", "android-app", "kotlin-android"]
ANDROID_SCORE_KEYWORDS = {
    "high": ["android", "kotlin-android"],
    "medium": ["mobile", "kotlin", "jetpack-compose"],
    "low": ["java", "apk", "gradle"],
}
ANDROID_PRIMARY_LANGUAGES = ["kotlin", "java"]
ANDROID_SECONDARY_LANGUAGES = ["dart", "c++"]
ANDROID_FRAMEWORKS = ["jetpack-compose", "android-jetpack"]

# goreleaser/nfpm emit Alpine Linux `.apk` packages carrying OS/arch tokens.
_ALPINE_APK_RE = re.compile(r"(^|[^a-z0-9])(linux|amd64|386)([^a-z0-9]|$)")


def _utcnow() -> datetime:
    """Naive UTC now, compatible with Python 3.9+ without deprecation warnings."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_next_link(link_header: Optional[str]) -> Optional[str]:
    if not link_header:
        return None
    match = _LINK_NEXT_RE.search(link_header)
    return match.group(1) if match else None


def _parse_iso_naive(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        s = value.replace("Z", "")
        if "+" in s:
            s = s.split("+")[0]
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _is_force_refresh() -> bool:
    return os.environ.get("FORCE_REFRESH", "").lower() in ("true", "1", "yes")


def get_token(category: str) -> str:
    """Return dedicated token for a category, or fall back to GITHUB_TOKEN."""
    token = os.environ.get(f"GH_TOKEN_{category.upper().replace('-', '_')}") or CATEGORY_TOKENS.get(category)
    token = token or os.environ.get("GITHUB_TOKEN")
    if not token:
        print(
            f"ERROR: No token for '{category}'. Set GH_TOKEN_* or GITHUB_TOKEN.",
            file=sys.stderr,
        )
        sys.exit(1)
    return token


def _is_blocked(repo: dict) -> bool:
    """Return True if the repo's topics or description contain blocked terms."""
    topics = {t.lower() for t in repo.get("topics", [])}
    if topics & BLOCKED_TOPICS:
        return True
    desc = (repo.get("description") or "").lower()
    return any(term in desc for term in BLOCKED_TOPICS)


def is_android_apk(name: str) -> bool:
    """Return True for Android `.apk` filenames while excluding Alpine packages."""
    lowered = name.lower()
    return lowered.endswith(".apk") and not _ALPINE_APK_RE.search(lowered)


def select_android_apk(assets: list[dict]) -> Optional[dict]:
    """Pick the primary installable Android APK asset from a release's assets."""
    apks = [a for a in assets if is_android_apk(a.get("name", ""))]
    if not apks:
        return None

    def _priority(asset: dict) -> tuple[int, int, int]:
        name = asset.get("name", "").lower()
        is_release = int("debug" not in name and "unsigned" not in name)
        is_universal = int("universal" in name)
        is_arm64 = int("arm64" in name)
        return (is_release, is_universal, is_arm64)

    return max(apks, key=_priority)


def find_latest_android_release(stable_releases: list[dict]) -> Optional[tuple[dict, dict]]:
    """
    Find the newest stable release shipping an Android APK (newest-first input).

    Returns `(release, apk_asset)` unless the Android build is more than
    `STALE_PLATFORM_DAYS` older than the repo's newest stable release.
    """
    if not stable_releases:
        return None
    latest_date = _parse_iso_naive(stable_releases[0].get("published_at"))
    for release in stable_releases:
        apk_asset = select_android_apk(release.get("assets", []))
        if not apk_asset:
            continue
        rel_date = _parse_iso_naive(release.get("published_at"))
        if latest_date and rel_date and (latest_date - rel_date).days > STALE_PLATFORM_DAYS:
            return None
        return release, apk_asset
    return None


# ─── Data classes ─────────────────────────────────────────────────────────────


@dataclass
class ReleaseInfo:
    """Cached Android release metadata for a repository."""

    has_android_release: bool = False
    published_at: Optional[str] = None
    tag: Optional[str] = None
    apk_asset: Optional[dict] = None
    total_downloads: int = 0


@dataclass
class RepoCandidate:
    id: int
    name: str
    full_name: str
    owner_login: str
    owner_avatar: str
    description: Optional[str]
    default_branch: str
    html_url: str
    stars: int
    forks: int
    language: Optional[str]
    topics: list[str]
    releases_url: str
    updated_at: str
    created_at: str
    pushed_at: Optional[str] = None
    score: int = 0
    recent_stars_velocity: float = 0.0
    latest_release_date: Optional[str] = None
    release_tag: Optional[str] = None
    apk_asset: Optional[dict] = None
    download_count: int = 0
    open_issues: int = 0
    archived: bool = False

    def to_summary(self, category: str = "trending") -> dict:
        platform_release = {
            "tag": self.release_tag,
            "publishedAt": self.latest_release_date,
        }
        apk = self.apk_asset or {}
        base = {
            "id": self.id,
            "name": self.name,
            "fullName": self.full_name,
            "owner": {"login": self.owner_login, "avatarUrl": self.owner_avatar},
            "description": self.description,
            "defaultBranch": self.default_branch,
            "htmlUrl": self.html_url,
            "stargazersCount": self.stars,
            "forksCount": self.forks,
            "language": self.language,
            "topics": self.topics,
            "releasesUrl": self.releases_url,
            "updatedAt": self.updated_at,
            "createdAt": self.created_at,
            "pushedAt": self.pushed_at,
            "downloadCount": self.download_count,
            "openIssuesCount": self.open_issues,
            "archived": self.archived,
            "hasInstallersAndroid": True,
            "platformReleases": {"android": platform_release},
            "androidApk": {
                "tag": self.release_tag,
                "fileName": apk.get("name"),
                "apkUrl": apk.get("browser_download_url"),
                "size": apk.get("size"),
                "publishedAt": self.latest_release_date,
            },
        }

        if self.latest_release_date:
            base["latestReleaseDate"] = self.latest_release_date
            recency = self._release_age_days()
            base["releaseRecency"] = recency
            if recency == 0:
                base["releaseRecencyText"] = "Released today"
            elif recency == 1:
                base["releaseRecencyText"] = "Released yesterday"
            else:
                base["releaseRecencyText"] = f"Released {recency} days ago"

        if category == "trending":
            base["trendingScore"] = round(self.score + (self.recent_stars_velocity * 10), 2)
        elif category == "most-popular":
            base["popularityScore"] = self.stars + (self.forks * 2)

        return base

    def _release_age_days(self) -> int:
        rd = _parse_iso_naive(self.latest_release_date)
        if not rd:
            return 999
        return max(0, (_utcnow() - rd).days)


# ─── Async GitHub API client ──────────────────────────────────────────────────


class GitHubClient:
    """Async GitHub API client with sliding-window search pacing and retries."""

    def __init__(self, token: str, release_cache: Optional[dict[str, ReleaseInfo]] = None):
        self._headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github.v3+json",
        }
        self._sem = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        self._search_sem = asyncio.Semaphore(MAX_SEARCH_CONCURRENT)
        self._session: Optional[aiohttp.ClientSession] = None
        self._request_count = 0
        self._rate_remaining = 5000
        self._rate_reset: Optional[float] = None
        self._search_call_times: collections.deque = collections.deque()
        self._search_rate_lock = asyncio.Lock()
        self.release_cache: dict[str, ReleaseInfo] = release_cache if release_cache is not None else {}

    async def __aenter__(self):
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
        self._session = aiohttp.ClientSession(headers=self._headers, timeout=timeout)
        return self

    async def __aexit__(self, *exc):
        if self._session:
            await self._session.close()

    async def _wait_for_rate_limit(self):
        if self._rate_remaining < 10 and self._rate_reset:
            wait = self._rate_reset - time.time() + 2
            if wait > 60:
                print(
                    f"  Rate limit exhausted ({self._rate_remaining} remaining, "
                    f"reset in {wait:.0f}s) — skipping wait"
                )
                return
            if wait > 0:
                print(f"  Rate limit low ({self._rate_remaining}), waiting {wait:.0f}s...")
                await asyncio.sleep(wait)

    def _update_rate_info(self, headers, url: str):
        if headers.get("X-RateLimit-Resource", "") == "search" or "/search/" in url:
            return
        remaining = headers.get("X-RateLimit-Remaining")
        reset = headers.get("X-RateLimit-Reset")
        if remaining is not None:
            self._rate_remaining = int(remaining)
        if reset is not None:
            self._rate_reset = float(reset)

    async def _acquire_search_slot(self):
        async with self._search_rate_lock:
            now = time.time()
            while self._search_call_times and now - self._search_call_times[0] >= SEARCH_RATE_WINDOW:
                self._search_call_times.popleft()
            if len(self._search_call_times) >= SEARCH_RATE_LIMIT:
                wait = SEARCH_RATE_WINDOW - (now - self._search_call_times[0]) + 1
                if wait > 0:
                    print(f"    Search rate limit pacing: sleeping {wait:.0f}s")
                    await asyncio.sleep(wait)
            self._search_call_times.append(time.time())

    async def get(self, url: str, params: Optional[dict] = None, with_link: bool = False):
        if "/search/" in url:
            await self._acquire_search_slot()
        async with self._sem:
            await self._wait_for_rate_limit()
            for attempt in range(MAX_RETRIES):
                try:
                    async with self._session.get(url, params=params) as resp:
                        self._request_count += 1
                        self._update_rate_info(resp.headers, url)

                        if resp.status == 200:
                            data = await resp.json()
                            if with_link:
                                return data, None, _parse_next_link(resp.headers.get("Link"))
                            return data, None

                        if resp.status in (403, 429):
                            retry_after = resp.headers.get("Retry-After")
                            wait = int(retry_after) if retry_after and retry_after.isdigit() else (2 ** (attempt + 1))
                            if attempt < MAX_RETRIES - 1:
                                await asyncio.sleep(wait)
                                continue
                            return (None, "Rate limited", None) if with_link else (None, "Rate limited")

                        if 500 <= resp.status < 600 and attempt < MAX_RETRIES - 1:
                            await asyncio.sleep(2 ** attempt)
                            continue

                        err = f"HTTP {resp.status}"
                        return (None, err, None) if with_link else (None, err)

                except asyncio.TimeoutError:
                    if attempt < MAX_RETRIES - 1:
                        await asyncio.sleep(2 ** attempt)
                        continue
                    return (None, "Timeout", None) if with_link else (None, "Timeout")
                except Exception as exc:
                    if attempt < MAX_RETRIES - 1:
                        await asyncio.sleep(2 ** attempt)
                        continue
                    return (None, str(exc), None) if with_link else (None, str(exc))

            return (None, "Max retries exceeded", None) if with_link else (None, "Max retries exceeded")

    async def search_repos(self, query: str, sort: str = "stars", order: str = "desc", pages: int = 3) -> list[dict]:
        query = f"fork:true {query}"
        async with self._search_sem:
            data, err = await self.get(
                "https://api.github.com/search/repositories",
                params={"q": query, "sort": sort, "order": order, "per_page": 100, "page": 1},
            )
            if not data:
                print(f"    Search query failed: {err}")
                return []

            items = data.get("items", [])
            total = data.get("total_count", 0)
            actual_pages = min(pages, (total // 100) + 1, 10)

            if actual_pages > 1:
                tasks = [
                    self.get(
                        "https://api.github.com/search/repositories",
                        params={"q": query, "sort": sort, "order": order, "per_page": 100, "page": page},
                    )
                    for page in range(2, actual_pages + 1)
                ]
                for page_data, _ in await asyncio.gather(*tasks):
                    if page_data:
                        items.extend(page_data.get("items", []))

            return items

    async def get_android_release_info(self, owner: str, repo: str) -> ReleaseInfo:
        full_name = f"{owner}/{repo}"
        if full_name in self.release_cache:
            return self.release_cache[full_name]

        info = ReleaseInfo()
        url = f"https://api.github.com/repos/{full_name}/releases"
        params: Optional[dict] = {"per_page": 100}
        total_downloads = 0
        stable = []

        pages_fetched = 0
        while url and pages_fetched < MAX_RELEASE_PAGES:
            data, _, next_url = await self.get(url, params=params, with_link=True)
            pages_fetched += 1
            if not data or not isinstance(data, list):
                break
            for release in data:
                for asset in release.get("assets", []):
                    total_downloads += asset.get("download_count", 0) or 0
                if not release.get("draft") and not release.get("prerelease"):
                    stable.append(release)
            url = next_url
            params = None

        info.total_downloads = total_downloads
        found = find_latest_android_release(stable)
        if found:
            release, apk_asset = found
            info.has_android_release = True
            info.published_at = release.get("published_at")
            info.tag = release.get("tag_name")
            info.apk_asset = apk_asset

        self.release_cache[full_name] = info
        return info


# ─── Scoring & candidate collection ──────────────────────────────────────────


def calculate_android_score(repo: dict) -> int:
    score = 0
    topics = [t.lower() for t in repo.get("topics", [])]
    language = (repo.get("language") or "").lower()
    desc = (repo.get("description") or "").lower()

    for k in ANDROID_SCORE_KEYWORDS["high"]:
        if k in topics:
            score += 15
    for k in ANDROID_SCORE_KEYWORDS["medium"]:
        if k in topics:
            score += 8
    for k in ANDROID_SCORE_KEYWORDS["low"]:
        if k in topics:
            score += 3

    if language in ANDROID_PRIMARY_LANGUAGES:
        score += 20
    elif language in ANDROID_SECONDARY_LANGUAGES:
        score += 10

    for k in ANDROID_SCORE_KEYWORDS["high"]:
        if k in desc:
            score += 5
    for k in ANDROID_SCORE_KEYWORDS["medium"]:
        if k in desc:
            score += 3

    if any(c in topics or c in desc for c in ("cross-platform", "multiplatform", "multi-platform")):
        score += 15

    if any(fw in topics for fw in ANDROID_FRAMEWORKS):
        score += 10

    return score


def calculate_velocity(repo: dict) -> float:
    try:
        created = datetime.fromisoformat(repo["created_at"].replace("Z", "+00:00"))
        updated = datetime.fromisoformat(repo["updated_at"].replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        age_days = max((now - created).days, 1)
        days_since = (now - updated).days
        spd = repo["stargazers_count"] / age_days
        if days_since <= 7:
            spd *= 2.0
        elif days_since <= 30:
            spd *= 1.5
        elif days_since <= 90:
            spd *= 1.2
        return spd
    except Exception:
        return 0.0


def make_candidate(repo: dict, velocity: float = 0.0, score_weight: float = 1.0) -> RepoCandidate:
    return RepoCandidate(
        id=repo["id"],
        name=repo["name"],
        full_name=repo["full_name"],
        owner_login=repo["owner"]["login"],
        owner_avatar=repo["owner"]["avatar_url"],
        description=repo.get("description"),
        default_branch=repo.get("default_branch", "main"),
        html_url=repo["html_url"],
        stars=repo["stargazers_count"],
        forks=repo["forks_count"],
        language=repo.get("language"),
        topics=repo.get("topics", []),
        releases_url=repo["releases_url"],
        updated_at=repo["updated_at"],
        created_at=repo["created_at"],
        pushed_at=repo.get("pushed_at"),
        open_issues=repo.get("open_issues_count", 0),
        archived=repo.get("archived", False),
        score=int(calculate_android_score(repo) * score_weight),
        recent_stars_velocity=velocity,
    )


def _load_seeds() -> dict[str, list[str]]:
    if not os.path.exists(SEEDS_FILE):
        return {"owners": [], "repos": []}
    try:
        with open(SEEDS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return {
            "owners": [o.strip() for o in data.get("owners", []) if o and o.strip()],
            "repos": [r.strip() for r in data.get("repos", []) if r and r.strip()],
        }
    except Exception:
        return {"owners": [], "repos": []}


def _build_query(
    base_filters: str,
    topic: Optional[str] = None,
    language: Optional[str] = None,
) -> str:
    # GitHub Search returns 0 for parenthesized `(topic:a OR topic:b)` queries; use one topic per query.
    parts = [base_filters]
    if topic:
        parts.append(f"topic:{topic}")
    if language:
        parts.append(f"language:{language}")
    return " ".join(parts)


def _build_topic_specs(
    base_filters: str,
    topics: list[str],
    sort: str = "stars",
    pages: int = 5,
    weight: float = 1.0,
) -> list[dict]:
    return [
        {"query": _build_query(base_filters, topic=t), "sort": sort, "pages": pages, "weight": weight}
        for t in topics
    ]


def _build_seed_specs(base_filters: str = "archived:false", weight: float = 5.0) -> list[dict]:
    seeds = _load_seeds()
    specs = [
        {"query": f"user:{owner} {base_filters}", "sort": "updated", "pages": 2, "weight": weight}
        for owner in seeds["owners"]
    ]
    specs.extend(
        {"query": f"repo:{repo} {base_filters}", "sort": "stars", "pages": 1, "weight": weight}
        for repo in seeds["repos"]
    )
    return specs


async def _collect_candidates(
    client: GitHubClient,
    search_specs: list[dict],
    seen: set[str],
    compute_velocity: bool = False,
) -> list[RepoCandidate]:
    async def _run(spec: dict):
        items = await client.search_repos(
            spec["query"],
            sort=spec.get("sort", "stars"),
            order=spec.get("order", "desc"),
            pages=spec.get("pages", 3),
        )
        return items, spec.get("weight", 1.0)

    candidates: list[RepoCandidate] = []
    for items, weight in await asyncio.gather(*[_run(s) for s in search_specs]):
        for repo in items:
            fn = repo["full_name"]
            if fn in seen:
                continue
            seen.add(fn)
            if _is_blocked(repo):
                continue
            vel = calculate_velocity(repo) if compute_velocity else 0.0
            candidates.append(make_candidate(repo, velocity=vel, score_weight=weight))
    return candidates


async def verify_android_installers(
    client: GitHubClient,
    candidates: list[RepoCandidate],
    max_age_days: Optional[int] = None,
    budget: Optional[int] = None,
) -> list[RepoCandidate]:
    """Verify candidates have a stable release shipping an installable Android `.apk`."""
    print(f"  Verifying Android APKs for {len(candidates)} candidates...")
    results: list[RepoCandidate] = []
    now = _utcnow()
    budget_floor = max(RATE_LIMIT_FLOOR, client._rate_remaining - budget) if budget is not None else RATE_LIMIT_FLOOR

    async def check_one(candidate: RepoCandidate) -> Optional[RepoCandidate]:
        info = await client.get_android_release_info(candidate.owner_login, candidate.name)
        if not info.has_android_release or not info.published_at:
            return None

        if max_age_days:
            rd = _parse_iso_naive(info.published_at)
            if not rd or (now - rd).days > max_age_days or rd > now + timedelta(hours=1):
                return None

        candidate.latest_release_date = info.published_at
        candidate.release_tag = info.tag
        candidate.apk_asset = info.apk_asset
        candidate.download_count = info.total_downloads
        return candidate

    for i in range(0, len(candidates), RELEASE_CHECK_BATCH):
        batch = candidates[i : i + RELEASE_CHECK_BATCH]
        for r in await asyncio.gather(*[check_one(c) for c in batch], return_exceptions=True):
            if isinstance(r, RepoCandidate):
                results.append(r)

        done = min(i + RELEASE_CHECK_BATCH, len(candidates))
        if done % 100 == 0 or done == len(candidates):
            print(f"    Progress: {done}/{len(candidates)} checked, {len(results)} verified "
                  f"(rate limit: {client._rate_remaining})")

        if client._rate_remaining < budget_floor:
            print(f"    Budget/rate floor reached ({client._rate_remaining} remaining), stopping at {done}/{len(candidates)}")
            break

    return results


# ─── Category fetchers ────────────────────────────────────────────────────────


async def fetch_trending(client: GitHubClient, budget: Optional[int] = None) -> list[dict]:
    print("\n" + "=" * 60)
    print("TRENDING — ANDROID")
    print("=" * 60)

    seen: set[str] = set()
    specs = _build_seed_specs()

    for days, min_stars, weight in [(30, 100, 1.5), (180, 100, 1.0), (365, 20, 0.8)]:
        past = (_utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
        base = f"stars:>{min_stars} archived:false pushed:>={past}"
        specs.extend(_build_topic_specs(base, ANDROID_TOPICS, sort="stars", pages=5, weight=weight))

    past = (_utcnow() - timedelta(days=365)).strftime("%Y-%m-%d")
    for lang, min_stars in (("kotlin", 500), ("java", 1000)):
        specs.append({"query": _build_query(f"stars:>{min_stars} archived:false pushed:>={past}", language=lang), "sort": "stars", "pages": 5, "weight": 0.8})

    specs.append({"query": f"stars:>5000 archived:false pushed:>={past}", "sort": "stars", "pages": 5, "weight": 0.6})

    for framework_topic in ("flutter", "react-native", "cross-platform"):
        specs.append({
            "query": _build_query(f"stars:>100 archived:false pushed:>={past}", topic=framework_topic),
            "sort": "stars", "pages": 5, "weight": 0.7,
        })

    for kw_query, min_stars, pages in (
        ("iptv android", 10, 2),
        ("m3u8 android", 10, 2),
        ("clock android", 30, 1),
        ("alarm clock android", 30, 1),
        ("flashlight android", 5, 1),
        ("habit tracker android", 20, 1),
        ("podcast android", 20, 1),
        ("wallpaper android", 30, 1),
        ("battery monitor android", 10, 1),
        ("charging limit battery android", 10, 1),
        ("reddit client android", 20, 1),
        ("lemmy android", 10, 1),
        ("hacker news android", 20, 1),
        ("forum client android", 10, 1),
        ("inventory android", 5, 1),
        ("grocy android", 5, 1),
        ("public transport android", 10, 1),
        ("transit android", 20, 1),
        ("gtfs android", 10, 1),
        ("shopping list android", 5, 1),
        ("grocery list android", 5, 1),
        ("translator android", 30, 1),
        ("dictionary android", 30, 1),
        ("video call android", 20, 1),
        ("sip voip android", 20, 1),
        ("jitsi mumble android", 10, 1),
        ("calculator android", 20, 1),
        ("scientific calculator android", 10, 1),
        ("graphing calculator android", 10, 1),
    ):
        specs.append({"query": f"{kw_query} stars:>{min_stars} archived:false pushed:>={past}", "sort": "stars", "pages": pages, "weight": 1.0})

    candidates = await _collect_candidates(client, specs, seen, compute_velocity=True)
    print(f"  {len(candidates)} candidates from {len(seen)} unique repos")
    candidates.sort(key=lambda c: c.score + c.recent_stars_velocity * 10, reverse=True)
    verified = await verify_android_installers(client, candidates, budget=budget)
    print(f"  Verified {len(verified)} trending Android repos")
    return [r.to_summary("trending") for r in verified]


async def fetch_new_releases(client: GitHubClient, budget: Optional[int] = None) -> list[dict]:
    print("\n" + "=" * 60)
    print("NEW RELEASES — ANDROID")
    print("=" * 60)

    past14 = (_utcnow() - timedelta(days=NEW_RELEASE_MAX_DAYS)).strftime("%Y-%m-%d")
    seen: set[str] = set()
    specs = _build_seed_specs(f"archived:false pushed:>={past14}")

    for days, min_stars, sort in [(7, 5, "updated"), (14, 0, "updated")]:
        past = (_utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
        base = f"stars:>{min_stars} archived:false pushed:>={past}"
        specs.extend(_build_topic_specs(base, ANDROID_TOPICS, sort=sort, pages=5))

    for lang, min_stars in (("kotlin", 20), ("java", 50)):
        specs.append({"query": _build_query(f"stars:>{min_stars} archived:false pushed:>={past14}", language=lang), "sort": "updated", "pages": 5})

    specs.append({"query": f"stars:>1000 archived:false pushed:>={past14}", "sort": "updated", "pages": 5})

    for framework_topic in ("flutter", "react-native"):
        specs.append({"query": _build_query(f"stars:>10 archived:false pushed:>={past14}", topic=framework_topic), "sort": "updated", "pages": 5})

    for kw_query in ("iptv android", "m3u8"):
        specs.append({"query": f"{kw_query} stars:>10 archived:false pushed:>={past14}", "sort": "updated", "pages": 2})

    candidates = await _collect_candidates(client, specs, seen)
    print(f"  {len(candidates)} candidates")
    candidates.sort(key=lambda c: c.updated_at, reverse=True)
    verified = await verify_android_installers(
        client, candidates, max_age_days=NEW_RELEASE_MAX_DAYS, budget=budget,
    )
    verified.sort(key=lambda r: r.latest_release_date or "", reverse=True)
    print(f"  Verified {len(verified)} Android repos released <= {NEW_RELEASE_MAX_DAYS}d ago")
    return [r.to_summary("new-releases") for r in verified]


async def fetch_most_popular(client: GitHubClient, budget: Optional[int] = None) -> list[dict]:
    print("\n" + "=" * 60)
    print("MOST POPULAR — ANDROID")
    print("=" * 60)

    seen: set[str] = set()
    one_year = (_utcnow() - timedelta(days=365)).strftime("%Y-%m-%d")
    specs = []

    base = f"stars:>{MOST_POPULAR_MIN_STARS} archived:false pushed:>={one_year}"
    specs.extend(_build_topic_specs(base, ANDROID_TOPICS, sort="stars", pages=5))

    for lang in ANDROID_PRIMARY_LANGUAGES + ANDROID_SECONDARY_LANGUAGES[:1]:
        specs.append({"query": _build_query(base, language=lang), "sort": "stars", "pages": 5})

    for min_stars in (20000, MOST_POPULAR_MIN_STARS):
        specs.append({"query": f"stars:>{min_stars} archived:false pushed:>={one_year}", "sort": "stars", "pages": 5})

    for framework_topic in ("flutter", "react-native", "cross-platform"):
        specs.append({"query": _build_query(base, topic=framework_topic), "sort": "stars", "pages": 5})

    candidates = await _collect_candidates(client, specs, seen)
    print(f"  {len(candidates)} candidates from {len(seen)} unique repos")
    candidates.sort(key=lambda c: c.stars, reverse=True)
    verified = await verify_android_installers(client, candidates, budget=budget)
    verified.sort(key=lambda c: c.stars, reverse=True)
    print(f"  Verified {len(verified)} most popular Android repos")
    return [r.to_summary("most-popular") for r in verified]


# ─── Cache I/O ────────────────────────────────────────────────────────────────


def _catalog_path(category: str) -> str:
    return os.path.join(CATALOG_DIR, *category.split("/")) + ".json"


def _min_threshold_for(category: str) -> int:
    return 10 if category == "new-releases" else 30


def _load_existing_count(category: str) -> int:
    try:
        with open(_catalog_path(category), encoding="utf-8") as f:
            return json.load(f).get("totalCount", 0)
    except Exception:
        return 0


def load_cache(category: str) -> Optional[dict]:
    if _is_force_refresh():
        print(f"  Force refresh: skipping cache for {category}")
        return None
    cache_file = _catalog_path(category)
    if not os.path.exists(cache_file):
        return None
    try:
        with open(cache_file, encoding="utf-8") as f:
            data = json.load(f)
        count = data.get("totalCount", 0)
        if count < _min_threshold_for(category):
            print(f"  Cache for {category}: only {count} repos — refetching")
            return None
        last = datetime.fromisoformat(data["lastUpdated"].replace("Z", "+00:00"))
        age_h = (datetime.now(timezone.utc) - last).total_seconds() / 3600
        if age_h < CACHE_VALIDITY_HOURS:
            print(f"  Cache hit: {category} ({age_h:.1f}h old, {count} repos)")
            return data
    except Exception as exc:
        print(f"  Cache error {category}: {exc}")
    return None


def save_data(category: str, repos: list[dict], timestamp: str):
    out = {
        "category": category,
        "platform": "android",
        "lastUpdated": timestamp,
        "totalCount": len(repos),
        "repositories": repos,
    }
    path = _catalog_path(category)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    print(f"  Saved {len(repos)} repos -> {path}")


def _save_with_guard(category: str, repos: list[dict], timestamp: str, min_threshold: Optional[int] = None):
    if not repos:
        existing = _load_existing_count(category)
        print(f"  0 repos fetched for {category} — preserving existing cache ({existing} repos)")
        return
    threshold = min_threshold if min_threshold is not None else _min_threshold_for(category)
    if len(repos) < threshold:
        existing = _load_existing_count(category)
        if existing >= threshold:
            print(f"  Only {len(repos)} repos fetched for {category}, keeping {existing} cached repos")
            return
    save_data(category, repos, timestamp)


# ─── Main orchestrator ────────────────────────────────────────────────────────


async def _token_owner(token: str) -> str:
    """Return GitHub login for a token to detect same-account rate-limit pools."""
    async with GitHubClient(token) as probe:
        data, _ = await probe.get("https://api.github.com/user")
        if isinstance(data, dict) and data.get("login"):
            return f"user:{data['login']}"
    return f"token:{token}"


async def main():
    timestamp = _utcnow().isoformat() + "Z"
    start = time.time()
    total_requests = 0
    shared_release_cache: dict[str, ReleaseInfo] = {}
    prior_security_cache = load_security_cache(CATALOG_DIR)

    categories = [
        ("trending", fetch_trending),
        ("new-releases", fetch_new_releases),
        ("most-popular", fetch_most_popular),
    ]
    tokens = [get_token(name) for name, _ in categories]
    owners = {tok: await _token_owner(tok) for tok in dict.fromkeys(tokens)}
    shared_pool = len({owners[t] for t in tokens}) < len(categories)
    if shared_pool:
        print("Detected shared GitHub rate-limit pool across tokens; splitting Core API budget across categories.")

    for idx, (cat_name, fetch_fn) in enumerate(categories):
        if load_cache(cat_name):
            continue

        async with GitHubClient(tokens[idx], release_cache=shared_release_cache) as client:
            budget = None
            data, _ = await client.get("https://api.github.com/rate_limit")
            if data:
                remaining = data.get("resources", {}).get("core", {}).get("remaining", 0)
                if shared_pool:
                    slots_left = len(categories) - idx
                    budget = max((remaining - RATE_LIMIT_FLOOR) // slots_left, 100)
                    client._rate_remaining = budget + RATE_LIMIT_FLOOR
                else:
                    budget = max(remaining - RATE_LIMIT_FLOOR, 100)

            repos = await fetch_fn(client, budget=budget)
            _save_with_guard(cat_name, repos, timestamp)
            total_requests += client._request_count

    found_icons, total_icons = await enrich_catalog_icons(CATALOG_DIR)
    print(f"Resolved app icons for {found_icons}/{total_icons} unique repos")

    scanned_sec, cached_sec, rejected_sec = await enrich_catalog_security(
        CATALOG_DIR, prior_cache=prior_security_cache,
    )
    print(f"APK security check: scanned={scanned_sec}, cached={cached_sec}, excluded={rejected_sec}")

    counts = build_categories_catalog(CATALOG_DIR, timestamp=timestamp)
    non_empty = sum(1 for c in counts.values() if c > 0)
    print(f"Classified {counts.get('all', 0)} repos into {len(counts)} categories ({non_empty} non-empty)")

    elapsed = time.time() - start
    print(f"\nDone in {elapsed:.1f}s ({total_requests} API requests)")


if __name__ == "__main__":
    asyncio.run(main())
