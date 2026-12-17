"""
Discover the real application icon URL for an Android GitHub repository.

Ports `com.samyak.gitcore.util.IconResolver` path priorities and ecosystem
ordering, probing `raw.githubusercontent.com` via lightweight async HEAD
requests (consumes zero GitHub REST API quota).
"""

import asyncio
import json
import os
from typing import Optional

import aiohttp

DEFAULT_FALLBACK_BRANCHES = ("main", "master")
ICON_CONCURRENCY = 50
ICON_TIMEOUT_S = 10

_CROSS_PLATFORM_LANGUAGES = {"dart", "javascript", "typescript"}
_DOTNET_LANGUAGES = {"c#"}

_METADATA_PATHS = (
    "fastlane/metadata/android/en-US/images/icon.png",
    "fastlane/metadata/android/en-US/images/icon.webp",
    "fastlane/metadata/android/en/images/icon.png",
    "fastlane/metadata/android/images/icon.png",
    "metadata/en-US/images/icon.png",
    "metadata/android/en-US/images/icon.png",
    "app/src/main/ic_launcher-playstore.png",
    "app/src/main/ic_launcher-web.png",
    "composeApp/src/androidMain/ic_launcher-playstore.png",
    "composeApp/src/androidMain/ic_launcher-web.png",
    "androidApp/src/main/ic_launcher-playstore.png",
    "androidApp/src/main/ic_launcher-web.png",
    "android/app/src/main/ic_launcher-playstore.png",
    "android/app/src/main/ic_launcher-web.png",
)

_NATIVE_PATHS = (
    "app/src/main/res/mipmap-xxxhdpi/ic_launcher.webp",
    "app/src/main/res/mipmap-xxxhdpi/ic_launcher.png",
    "app/src/main/res/mipmap-xxxhdpi/ic_launcher_round.webp",
    "app/src/main/res/mipmap-xxxhdpi/ic_launcher_round.png",
    "app/src/main/res/mipmap-xxxhdpi/ic_launcher_foreground.webp",
    "app/src/main/res/mipmap-xxxhdpi/ic_launcher_foreground.png",
    "app/src/main/res/drawable/app_icon.png",
    "app/src/main/res/drawable/app_icon.webp",
    "app/src/main/res/drawable/ic_launcher.png",
    "app/src/main/res/drawable/ic_launcher.webp",
    "app/src/main/res/mipmap-xxhdpi/ic_launcher.webp",
    "app/src/main/res/mipmap-xxhdpi/ic_launcher.png",
    "app/src/main/res/mipmap-xxhdpi/ic_launcher_foreground.webp",
    "app/src/main/res/mipmap-xhdpi/ic_launcher.webp",
    "app/src/main/res/mipmap-xhdpi/ic_launcher.png",
    "app/src/main/res/mipmap-hdpi/ic_launcher.webp",
    "app/src/main/res/mipmap-hdpi/ic_launcher.png",
)

_COMPOSE_KMM_PATHS = (
    "composeApp/src/androidMain/res/mipmap-xxxhdpi/ic_launcher.webp",
    "composeApp/src/androidMain/res/mipmap-xxxhdpi/ic_launcher.png",
    "composeApp/src/androidMain/res/mipmap-xxxhdpi/ic_launcher_round.webp",
    "composeApp/src/androidMain/res/mipmap-xxxhdpi/ic_launcher_round.png",
    "composeApp/src/androidMain/res/mipmap-xxxhdpi/ic_launcher_foreground.webp",
    "composeApp/src/androidMain/res/drawable/app_icon.png",
    "composeApp/src/commonMain/composeResources/drawable/icon.png",
    "composeApp/src/commonMain/composeResources/drawable/app_icon.png",
    "androidApp/src/main/res/mipmap-xxxhdpi/ic_launcher.webp",
    "androidApp/src/main/res/mipmap-xxxhdpi/ic_launcher.png",
    "androidApp/src/main/res/mipmap-xxxhdpi/ic_launcher_round.webp",
    "androidApp/src/main/res/mipmap-xxxhdpi/ic_launcher_round.png",
    "androidApp/src/main/res/mipmap-xxxhdpi/ic_launcher_foreground.webp",
    "androidApp/src/main/res/drawable/app_icon.png",
    "androidApp/src/main/res/mipmap-hdpi/ic_launcher_foreground.webp",
)

_CROSS_PLATFORM_PATHS = (
    "android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.webp",
    "android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.png",
    "android/app/src/main/res/mipmap-xxxhdpi/ic_launcher_round.webp",
    "android/app/src/main/res/mipmap-xxxhdpi/ic_launcher_round.png",
    "android/app/src/main/res/mipmap-xxxhdpi/ic_launcher_foreground.webp",
    "android/app/src/main/res/drawable/app_icon.png",
    "android/app/src/main/res/mipmap-xxhdpi/ic_launcher.webp",
    "android/app/src/main/res/mipmap-xxhdpi/ic_launcher.png",
    "assets/images/icon.png",
    "assets/icon.png",
    "assets/images/adaptive-icon.png",
)

_DOTNET_PATHS = (
    "Platforms/Android/Resources/mipmap-xxxhdpi/appicon.png",
    "Platforms/Android/Resources/mipmap-xxxhdpi/ic_launcher.webp",
    "Platforms/Android/Resources/mipmap-xxxhdpi/ic_launcher.png",
    "Platforms/Android/Resources/mipmap-xxxhdpi/app_icon.png",
    "Platforms/Android/Resources/mipmap-hdpi/ic_launcher.png",
    "Resources/AppIcon/appicon.svg",
)


def classify_ecosystem(raw_language: Optional[str]) -> str:
    """Map repository primary language to icon path ecosystem priority."""
    lang = (raw_language or "").strip().lower()
    if lang in _CROSS_PLATFORM_LANGUAGES:
        return "CROSS_PLATFORM"
    if lang in _DOTNET_LANGUAGES:
        return "DOTNET_MAUI"
    return "NATIVE_ANDROID"


def _dynamic_paths(clean_name: str) -> tuple[str, ...]:
    return (
        f"src/{clean_name}.Android/Icon.png",
        f"src/{clean_name}.Android/icon.png",
        f"src/{clean_name}.Android/Icon.svg",
        f"src/{clean_name}.Android/icon.svg",
        f"src/{clean_name}.Android/app_icon.png",
        f"src/{clean_name}.Android/ic_launcher-web.png",
        f"src/{clean_name}.Android/res/mipmap-xxxhdpi/ic_launcher.png",
        f"src/{clean_name}.Android/Resources/mipmap-xxxhdpi/ic_launcher.png",
        f"{clean_name}-android/src/main/res/mipmap-xxxhdpi/ic_launcher.webp",
        f"{clean_name}-android/src/main/res/mipmap-xxxhdpi/ic_launcher.png",
        f"{clean_name}-android/src/main/res/mipmap-xxxhdpi/ic_launcher_round.png",
        f"{clean_name}-android/src/main/res/mipmap-xxxhdpi/ic_launcher_foreground.webp",
        f"{clean_name}-android/src/main/ic_launcher-web.png",
        f"{clean_name}-android/src/main/res/drawable/app_icon.png",
        f"{clean_name}/src/main/res/mipmap-xxxhdpi/ic_launcher.webp",
        f"{clean_name}/src/main/res/mipmap-xxxhdpi/ic_launcher.png",
        f"{clean_name}/src/main/res/mipmap-xxxhdpi/ic_launcher_foreground.webp",
        f"{clean_name}/src/main/ic_launcher-web.png",
    )


def _doc_paths(clean_name: str) -> tuple[str, ...]:
    return (
        f"doc/image/{clean_name}.png",
        f"doc/image/{clean_name}.svg",
        "doc/image/logo.png",
        "doc/image/logo.svg",
        "doc/image/icon.png",
        "doc/image/icon.svg",
        f"docs/image/{clean_name}.png",
        f"docs/image/{clean_name}.svg",
        "docs/image/logo.png",
        "docs/image/logo.svg",
        "docs/image/icon.png",
        "docs/image/icon.svg",
        f"docs/{clean_name}.png",
        f"docs/{clean_name}.svg",
        "docs/logo.png",
        "docs/icon.png",
        "app/smartphone/icon.png",
        "app/smartphone/icon.svg",
        "app/smartphone/logo.png",
        "app/smartphone/logo.svg",
        "smartphone/icon.png",
        "smartphone/icon.svg",
        "smartphone/logo.png",
        "smartphone/logo.svg",
        f"assets/{clean_name}.png",
        f"assets/{clean_name}.svg",
        "assets/logo.png",
        "images/rounded_default.png",
        "images/default.png",
        "image/rounded_default.png",
        "image/default.png",
        "images/app_logo.png",
        "images/app_logo.svg",
        "image/app_logo.png",
        "image/app_logo.svg",
        f"images/{clean_name}.png",
        f"images/{clean_name}.svg",
        "logo.png",
        "icon.png",
        "logo.svg",
        "icon.svg",
        f"{clean_name}.png",
        f"{clean_name}.svg",
    )


def build_candidate_urls(
    owner: str,
    name: str,
    default_branch: Optional[str],
    raw_language: Optional[str],
    fallback_branches: tuple[str, ...] = DEFAULT_FALLBACK_BRANCHES,
) -> list[str]:
    """Generate prioritized raw.githubusercontent.com icon URLs matching IconResolver."""
    clean_name = name.strip().strip("/")
    clean_owner = owner.strip().strip("/")
    if not clean_name or not clean_owner:
        return []

    dynamic = _dynamic_paths(clean_name)
    docs = _doc_paths(clean_name)
    ecosystem = classify_ecosystem(raw_language)

    if ecosystem == "CROSS_PLATFORM":
        paths = _METADATA_PATHS + _CROSS_PLATFORM_PATHS + _NATIVE_PATHS + _COMPOSE_KMM_PATHS + _DOTNET_PATHS + dynamic + docs
    elif ecosystem == "DOTNET_MAUI":
        paths = _METADATA_PATHS + _DOTNET_PATHS + _CROSS_PLATFORM_PATHS + _NATIVE_PATHS + dynamic + _COMPOSE_KMM_PATHS + docs
    else:
        paths = _METADATA_PATHS + _NATIVE_PATHS + _COMPOSE_KMM_PATHS + dynamic + _CROSS_PLATFORM_PATHS + _DOTNET_PATHS + docs

    # Use default_branch when known; fall back to main/master only if default_branch is missing.
    branches = [default_branch.strip()] if default_branch and default_branch.strip() else list(fallback_branches)
    seen_branches: set[str] = set()
    unique_branches = [b for b in branches if not (b in seen_branches or seen_branches.add(b))]

    return [
        f"https://raw.githubusercontent.com/{clean_owner}/{clean_name}/{branch}/{path}"
        for branch in unique_branches
        for path in paths
    ]


async def _probe_first_icon(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    urls: list[str],
) -> Optional[str]:
    """Return the first URL returning HTTP 200, checking in priority batches."""
    batch_size = 8
    for i in range(0, len(urls), batch_size):
        batch = urls[i : i + batch_size]

        async def _check(url: str) -> bool:
            async with sem:
                try:
                    async with session.head(url, allow_redirects=True) as resp:
                        return resp.status == 200
                except Exception:
                    return False

        results = await asyncio.gather(*(_check(u) for u in batch))
        for url, ok in zip(batch, results):
            if ok:
                return url
    return None


async def resolve_icons_for_repos(repos: list[dict]) -> dict[str, Optional[str]]:
    """
    Resolve `iconUrl` for a list of repo summary dicts (`fullName`, `owner`, `name`, ...).

    Deduplicates by `fullName` and skips repos that already carry a non-empty `iconUrl`.
    """
    to_resolve: list[dict] = []
    icon_map: dict[str, Optional[str]] = {}

    for repo in repos:
        full_name = repo.get("fullName")
        if not full_name or full_name in icon_map:
            continue
        if repo.get("iconUrl"):
            icon_map[full_name] = repo["iconUrl"]
            continue
        icon_map[full_name] = None
        to_resolve.append(repo)

    if not to_resolve:
        return icon_map

    sem = asyncio.Semaphore(ICON_CONCURRENCY)
    timeout = aiohttp.ClientTimeout(total=ICON_TIMEOUT_S)
    headers = {"User-Agent": "awesome-repostore-icon-resolver/1.0"}

    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async def _resolve_one(repo: dict) -> tuple[str, Optional[str]]:
            full_name = repo["fullName"]
            owner = (repo.get("owner") or {}).get("login") or full_name.split("/", 1)[0]
            urls = build_candidate_urls(
                owner=owner,
                name=repo.get("name") or full_name.split("/", 1)[-1],
                default_branch=repo.get("defaultBranch"),
                raw_language=repo.get("language"),
            )
            return full_name, await _probe_first_icon(session, sem, urls)

        for idx in range(0, len(to_resolve), 40):
            chunk = to_resolve[idx : idx + 40]
            for full_name, icon_url in await asyncio.gather(*(_resolve_one(r) for r in chunk)):
                icon_map[full_name] = icon_url

    return icon_map


async def enrich_catalog_icons(catalog_dir: str) -> tuple[int, int]:
    """Resolve and write `iconUrl` into `trending.json`, `new-releases.json`, `most-popular.json`."""
    all_repos: list[dict] = []
    loaded: dict[str, dict] = {}

    for filename in ("trending.json", "new-releases.json", "most-popular.json"):
        path = os.path.join(catalog_dir, filename)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        loaded[path] = data
        all_repos.extend(data.get("repositories", []))

    icon_map = await resolve_icons_for_repos(all_repos)

    for path, data in loaded.items():
        for repo in data.get("repositories", []):
            repo["iconUrl"] = icon_map.get(repo.get("fullName"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    found_count = sum(1 for v in icon_map.values() if v)
    return found_count, len(icon_map)


if __name__ == "__main__":
    from categories import build_categories_catalog

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cat_dir = os.path.join(root, "catalog")
    found, total = asyncio.run(enrich_catalog_icons(cat_dir))
    build_categories_catalog(cat_dir)
    print(f"Resolved icons for {found}/{total} repositories")
