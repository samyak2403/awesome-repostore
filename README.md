# Awesome RepoStore (Android Catalog)

Automated GitHub repository discovery pipeline for **RepoStore**, focused exclusively on open-source **Android** applications that ship installable `.apk` releases.

## Catalog Layout

Generated JSON files live under `catalog/`:

```text
catalog/
  trending.json
  new-releases.json
  most-popular.json
  categories/
    all.json
    ai-chat.json
    browser.json
    ... (79 Android categories)
```

| File | Description | Sorting |
|---|---|---|
| `catalog/trending.json` | High star velocity + recent activity with `.apk` releases | `trendingScore` |
| `catalog/new-releases.json` | Stable Android `.apk` released within the last 14 days | `latestReleaseDate` |
| `catalog/most-popular.json` | Repos with 5,000+ stars and valid Android `.apk` releases | `stargazersCount` |
| `catalog/categories/<slug>.json` | Locally classified Android app categories (`cat_name_*`) | `stargazersCount` (`trendingScore` for `trending.json`) |

## Output JSON Format

Each file uses a `komi-store`-compatible envelope plus `androidApk` asset metadata and `categories`:

```json
{
  "category": "trending",
  "platform": "android",
  "lastUpdated": "2026-03-08T02:00:00Z",
  "totalCount": 1,
  "repositories": [
    {
      "id": 101,
      "name": "example-app",
      "fullName": "owner/example-app",
      "hasInstallersAndroid": true,
      "iconUrl": "https://raw.githubusercontent.com/owner/example-app/main/fastlane/metadata/android/en-US/images/icon.png",
      "categories": ["browser", "internet", "trending"],
      "platformReleases": {
        "android": {
          "tag": "v2.0.0",
          "publishedAt": "2026-03-06T12:00:00Z"
        }
      },
      "androidApk": {
        "tag": "v2.0.0",
        "fileName": "app-universal.apk",
        "apkUrl": "https://github.com/owner/example-app/releases/download/v2.0.0/app-universal.apk",
        "size": 12451840,
        "publishedAt": "2026-03-06T12:00:00Z"
      }
    }
  ]
}
```

## Android APK Filtering

- Only stable releases (no drafts or prereleases) with `.apk` assets count.
- Alpine Linux `.apk` packages (`linux`, `amd64`, `386` name tokens) and `.aab` Play Store bundles are excluded.
- If a multi-platform repository has not released an Android `.apk` within 365 days of its newest stable release, it is excluded.

## Usage

```bash
pip install -r pipelines/requirements.txt

# Single token
GITHUB_TOKEN=ghp_xxx python pipelines/sync_catalog.py

# Dedicated per-category tokens (optional, higher rate limits when from separate accounts)
GH_TOKEN_TRENDING=ghp_a GH_TOKEN_NEW_RELEASES=ghp_b GH_TOKEN_MOST_POPULAR=ghp_c \
  python pipelines/sync_catalog.py

# Force refresh (ignore 23h cache)
FORCE_REFRESH=true GITHUB_TOKEN=ghp_xxx python pipelines/sync_catalog.py

# Re-classify existing catalog/*.json into catalog/categories/*.json (0 GitHub API calls)
python pipelines/categories.py

# Resolve iconUrl across existing catalog/*.json via raw.githubusercontent.com HEAD checks
python pipelines/icon_resolver.py

# Verify release dates & APKs in catalog/new-releases.json
GITHUB_TOKEN=ghp_xxx python pipelines/verify_releases.py
```

## Tests

```bash
python -W error -X warn_default_encoding -m pytest
```
