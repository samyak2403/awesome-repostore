<p align="center">
  <img src="assets/logo.png" alt="Awesome RepoStore Logo" width="140" />
</p>

<h1 align="center">Awesome RepoStore (Android Catalog)</h1>

<p align="center">
  <a href="https://github.com/samyak2403/awesome-repostore"><img src="https://img.shields.io/badge/Platform-Android-3DDC84?logo=android&logoColor=white" alt="Platform: Android" /></a>
  <a href="https://github.com/samyak2403/awesome-repostore"><img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+" /></a>
  <a href="https://github.com/samyak2403/awesome-repostore/actions/workflows/sync_catalog.yml"><img src="https://github.com/samyak2403/awesome-repostore/actions/workflows/sync_catalog.yml/badge.svg" alt="Sync Android Catalog" /></a>
  <a href="https://github.com/samyak2403/awesome-repostore/actions/workflows/ci.yml"><img src="https://github.com/samyak2403/awesome-repostore/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="#catalog-layout"><img src="https://img.shields.io/badge/Categories-80-blue" alt="Categories: 80" /></a>
</p>

Automated GitHub repository discovery pipeline for **RepoStore**, focused exclusively on open-source **Android** applications that ship installable `.apk` releases.

---

## How to Use This Project

### Step 1: Fetch the Catalog JSON in Your Android App

You can consume the static JSON feeds directly from GitHub Raw URLs (no backend server or API key needed):

- **Trending:** `https://raw.githubusercontent.com/samyak2403/awesome-repostore/main/catalog/trending.json`
- **New Releases (<= 14 days):** `https://raw.githubusercontent.com/samyak2403/awesome-repostore/main/catalog/new-releases.json`
- **Most Popular (5,000+ stars):** `https://raw.githubusercontent.com/samyak2403/awesome-repostore/main/catalog/most-popular.json`
- **All Verified Apps:** `https://raw.githubusercontent.com/samyak2403/awesome-repostore/main/catalog/categories/all.json`
- **By Category Slug:** `https://raw.githubusercontent.com/samyak2403/awesome-repostore/main/catalog/categories/<slug>.json` (e.g. `ai-chat.json`, `browser.json`, `vpn.json`, `music-audio.json`)

### Step 2: Enable Daily Auto-Sync in GitHub Actions

1. Open your repository on GitHub: **Settings > Secrets and variables > Actions**.
2. Add repository secrets (use tokens from separate GitHub accounts for independent 5,000 req/hr pools):
   - `GH_TOKEN_TRENDING`
   - `GH_TOKEN_NEW_RELEASES`
   - `GH_TOKEN_MOST_POPULAR`
3. The workflow [`.github/workflows/sync_catalog.yml`](.github/workflows/sync_catalog.yml) runs daily at **02:00 UTC**, or you can trigger it manually via **Actions > Sync Android Catalog > Run workflow** (with optional `force_refresh`).

### Step 3: Run Locally

1. **Install dependencies:**
   ```bash
   pip install -r pipelines/requirements.txt
   ```
2. **Run the full Android catalog sync** (fetches GitHub repos, resolves `iconUrl`, and generates all 80 category JSONs):
   ```bash
   # Single token
   GITHUB_TOKEN=ghp_xxx python pipelines/sync_catalog.py

   # Separate per-category tokens (recommended)
   GH_TOKEN_TRENDING=ghp_a GH_TOKEN_NEW_RELEASES=ghp_b GH_TOKEN_MOST_POPULAR=ghp_c \
     python pipelines/sync_catalog.py

   # Force refresh (ignore 23h cache)
   FORCE_REFRESH=true GITHUB_TOKEN=ghp_xxx python pipelines/sync_catalog.py
   ```
3. **Run standalone enrichment / verification tools (0 GitHub Search quota):**
   ```bash
   # Re-resolve app iconUrl via raw.githubusercontent.com HEAD requests
   python pipelines/icon_resolver.py

   # Scan new/unverified APKs (signature, SHA-256, Ad/Analytics/Payment SDKs + optional VT_API_KEY)
   python pipelines/apk_check.py

   # Re-classify existing catalog/*.json into catalog/categories/*.json
   python pipelines/categories.py

   # Verify release dates & APKs in catalog/new-releases.json
   GITHUB_TOKEN=ghp_xxx python pipelines/verify_releases.py
   ```

---

## Catalog Layout

```text
catalog/
  trending.json
  new-releases.json
  most-popular.json
  categories/
    all.json
    ai-chat.json
    browser.json
    ... (80 Android categories)
```

| File | Description | Sorting |
|---|---|---|
| `catalog/trending.json` | High star velocity + recent activity with `.apk` releases | `trendingScore` |
| `catalog/new-releases.json` | Stable Android `.apk` released within the last 14 days | `latestReleaseDate` |
| `catalog/most-popular.json` | Repos with 5,000+ stars and valid Android `.apk` releases | `stargazersCount` |
| `catalog/categories/<slug>.json` | Locally classified Android app categories (`cat_name_*`) | `stargazersCount` (`trendingScore` for `trending.json`) |

## Output JSON Format

Each catalog file uses a standard Android catalog envelope with `iconUrl`, `androidApk`, `platformReleases`, and `categories`:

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
      },
      "apkSecurity": {
        "status": "verified",
        "verified": true,
        "signed": true,
        "signatureSchemes": ["v2+"],
        "sha256": "...",
        "adModules": [],
        "analyticsModules": [],
        "paymentModules": [],
        "trackerCount": 0,
        "vtDetected": null,
        "vtPermalink": null,
        "reason": null,
        "checkedAt": "2026-03-08T02:00:00Z"
      }
    }
  ]
}
```

## Android APK Filtering & Security

- Only stable releases (no drafts or prereleases) with `.apk` assets count.
- Alpine Linux `.apk` packages (`linux`, `amd64`, `386` name tokens) and `.aab` Play Store bundles are excluded.
- If a multi-platform repository has not released an Android `.apk` within 365 days of its newest stable release, it is excluded.
- [pipelines/apk_check.py](pipelines/apk_check.py) incrementally inspects APKs for valid ZIP/`AndroidManifest.xml`, v1/v2+ signing, SHA-256, embedded Ad/Analytics/Payment SDKs in `classes*.dex`, and optional VirusTotal hash lookup (`VT_API_KEY`); unsigned, corrupt, or VirusTotal-flagged APKs are excluded.

## Tests

```bash
python -W error -X warn_default_encoding -m pytest
```
