"""
Local Android category classification for RepoStore.

Classifies verified Android repositories from `catalog/trending.json`,
`catalog/new-releases.json`, and `catalog/most-popular.json` into the 79
Android app store categories under `catalog/categories/<slug>.json`, without
making any additional GitHub API requests.
"""

import json
import os
import re
from datetime import datetime, timezone
from typing import Optional

# (slug, display_name, android_string_key, keywords)
ANDROID_CATEGORIES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("all", "All", "cat_name_all", ()),
    ("ai-chat", "AI Chat", "cat_name_ai_chat", (
        "ai", "llm", "chatgpt", "openai", "claude", "gemini", "ollama", "copilot",
        "chatbot", "ai-chat", "ai-assistant", "artificial-intelligence", "local-llm",
        "ai-coding", "ai-coding-agent", "opencode", "claude-code", "codex",
    )),
    ("app-manager", "App Manager", "cat_name_app_manager", (
        "app-manager", "package-manager", "apk-installer", "split-apk", "shizuku",
        "debloater", "app-ops", "root-manager", "magisk", "kernelsu", "lsposed",
    )),
    ("app-store-updater", "App Store & Updater", "cat_name_app_store_updater", (
        "app-store", "appstore", "app store", "f-droid client", "fdroid client",
        "apk-updater", "apkupdater", "app-updater", "update-checker", "updater",
        "apk-downloader", "aurora-store", "orion-store", "neo-store", "droid-ify",
        "repo-client", "module-manager", "github-store", "repostore",
    )),
    ("battery", "Battery", "cat_name_battery", (
        "battery", "battery-saver", "battery-health", "battery-monitor", "battery-life",
        "battery-charger", "battery-alert", "charging-limit", "power-saver", "doze", "wakelock",
    )),
    ("bookmark", "Bookmark", "cat_name_bookmark", (
        "bookmark", "bookmarks", "read-later", "linkding", "wallabag", "pinboard", "raindrop",
    )),
    ("browser", "Browser", "cat_name_browser", (
        "browser", "web-browser", "webview", "chromium", "gecko", "firefox", "adblock-browser",
    )),
    ("calculator", "Calculator", "cat_name_calculator", (
        "calculator", "android-calculator", "scientific-calculator", "graphing-calculator", "math-solver",
    )),
    ("calendar-agenda", "Calendar & Agenda", "cat_name_calendar_agenda", (
        "calendar", "agenda", "caldav", "schedule", "events", "timetable",
    )),
    ("clock", "Clock", "cat_name_clock", (
        "clock", "alarm-clock", "alarmclock", "analog-clock", "digital-clock",
        "desk-clock", "deskclock", "world-clock", "timer", "countdown-timer",
        "stopwatch", "pomodoro-timer", "pomodoro-clock", "chronometer",
    )),
    ("cloud-storage", "Cloud Storage & File Sync", "cat_name_cloud_storage", (
        "cloud-storage", "file-sync", "nextcloud", "owncloud", "syncthing", "webdav",
        "s3", "google-drive", "dropbox", "rclone", "backup", "protondrive", "android-drive",
    )),
    ("connectivity", "Connectivity", "cat_name_connectivity", (
        "bluetooth", "bluetooth-low-energy", "airpods", "wifi", "wi-fi", "nfc", "usb", "otg",
        "hotspot", "tethering", "miracast", "chromecast", "dlna", "kdeconnect", "connectivity",
    )),
    ("contact", "Contact", "cat_name_contact", (
        "contact", "contacts", "address-book", "carddav", "vcard",
    )),
    ("development", "Development", "cat_name_development", (
        "developer-tools", "devtools", "terminal", "terminal-emulator", "git", "git-client",
        "github-app", "ide", "adb", "shell", "ssh", "compiler", "programming", "sdk",
        "api-client", "debugger", "json", "regex", "termux", "ai-coding", "opencode", "godot",
    )),
    ("dns-hosts", "DNS & Hosts", "cat_name_dns_hosts", (
        "dns", "doh", "dot", "dns-over-https", "hosts", "adblock", "ad-blocker",
        "pihole", "nextdns", "adguard", "tracker-blocker",
    )),
    ("draw", "Draw", "cat_name_draw", (
        "draw", "drawing", "sketch", "paint", "canvas", "whiteboard", "stylus", "illustration",
    )),
    ("ebook-reader", "eBook Reader", "cat_name_ebook_reader", (
        "ebook", "ebook-reader", "epub", "pdf-reader", "cbz", "cbr", "comic-reader",
        "manga-reader", "manga", "kindle", "fb2", "koreader", "opds",
    )),
    ("email", "Email", "cat_name_email", (
        "email", "e-mail", "mail", "imap", "smtp", "pgp-mail", "webmail", "thunderbird",
    )),
    ("file-encryption", "File Encryption & Vault", "cat_name_file_encryption", (
        "encryption", "encrypt", "vault", "cryptomator", "gocryptfs", "pgp", "gpg",
        "file-encryption", "secret-vault", "cipher",
    )),
    ("file-transfer", "File Transfer", "cat_name_file_transfer", (
        "file-transfer", "file-sharing", "localsend", "nearby-share", "airdrop",
        "ftp", "sftp", "smb", "file-manager", "explorer", "torrent", "downloader",
    )),
    ("firewall", "Firewall", "cat_name_firewall", (
        "firewall", "netguard", "iptables", "nftables", "packet-filter",
    )),
    ("finance-manager", "Finance Manager", "cat_name_finance_manager", (
        "finance", "budget", "expense", "expense-tracker", "accounting", "bookkeeping",
        "personal-finance", "firefly", "actual-budget", "ledger",
    )),
    ("flashlight", "Flashlight", "cat_name_flashlight", (
        "flashlight", "torch", "led-light", "strobe",
    )),
    ("forum", "Forum", "cat_name_forum", (
        "forum", "forums", "forum-client", "reddit-client", "reddit client", "for reddit",
        "lemmy", "hackernews", "hacker-news", "hacker news", "discourse", "flarum", "discuz", "4chan",
    )),
    ("gallery", "Gallery", "cat_name_gallery", (
        "gallery", "photo-gallery", "photos", "image-viewer", "immich", "photoprism",
        "exif", "album", "pixiv", "pixez",
    )),
    ("games", "Games", "cat_name_games", (
        "game", "games", "gaming", "game-emulator", "retroarch", "lemuroid", "melonds",
        "ppsspp", "dolphin-emu", "citra", "duckstation", "roguelike", "recomp", "zelda",
        "rom-library", "romm", "puzzle", "chess", "rpg", "minecraft", "2048", "sudoku", "arcade",
    )),
    ("graphics", "Graphics", "cat_name_graphics", (
        "graphics", "image-editor", "photo-editor", "svg", "vector", "pixel-art",
        "shader", "3d", "blender",
    )),
    ("habit-tracker", "Habit Tracker", "cat_name_habit_tracker", (
        "habit", "habit-tracker", "habit-tracking", "goal-tracking", "habits", "streak", "routine", "journal", "mood-tracker",
    )),
    ("icon-pack", "Icon Pack", "cat_name_icon_pack", (
        "icon-pack", "icons", "lawnicons", "adaptive-icons", "monochrome-icons",
    )),
    ("internet", "Internet", "cat_name_internet", (
        "internet", "web-browser", "rss", "feed-reader", "crawler", "scraper", "yt-dlp",
    )),
    ("inventory", "Inventory", "cat_name_inventory", (
        "inventory", "inventory-management", "stock-management", "stock-count",
        "warehouse", "homebox", "grocy", "pantry", "barcode-buddy",
    )),
    ("keyboard-ime", "Keyboard & IME", "cat_name_keyboard_ime", (
        "keyboard", "ime", "input-method", "florisboard", "helioboard", "spellcheck",
    )),
    ("launcher", "Launcher", "cat_name_launcher", (
        "launcher", "home-screen", "homescreen", "android-launcher", "minimal-launcher",
    )),
    ("local-media-player", "Local Media Player", "cat_name_local_media_player", (
        "local-player", "offline-player", "music-player", "audio-player",
        "mpv", "vlc", "flac", "mp3",
    )),
    ("location-tracker", "Location Tracker & Sharing", "cat_name_location_tracker", (
        "location", "gps", "owntracks", "geotracker", "gpx", "geocaching", "location-sharing",
    )),
    ("messaging", "Messaging", "cat_name_messaging", (
        "messaging", "chat", "messenger", "matrix", "xmpp", "telegram", "signal",
        "irc", "mastodon", "zulip", "discord", "whatsapp",
    )),
    ("money", "Money", "cat_name_money", (
        "money", "currency", "currency-converter", "splitwise", "bill-split", "crypto",
        "bitcoin", "monero", "stocks", "portfolio",
    )),
    ("multimedia", "Multimedia", "cat_name_multimedia", (
        "multimedia", "media", "ffmpeg", "screen-recorder", "camera", "gcam",
        "media-server", "jellyfin", "plex", "kodi",
    )),
    ("music-audio", "Music & Audio", "cat_name_music_audio", (
        "music", "audio", "equalizer", "recorder", "voice-recorder", "soundcloud",
        "spotify", "youtube-music", "subsonic", "navidrome", "lyrics", "tagger",
        "audiobook", "audiobooks", "audiobookshelf",
    )),
    ("video-players", "Video Players", "cat_name_video_players", (
        "video", "video-player", "mpv", "vlc", "iptv", "m3u", "m3u8", "m3u8-player", "hls",
        "youtube", "piped", "invidious", "newpipe", "aniyomi", "movie", "movies", "anime", "bilibili",
    )),
    ("music-practice", "Music Practice Tool", "cat_name_music_practice", (
        "metronome", "tuner", "guitar-tuner", "piano", "synth", "synthesizer",
        "chords", "sheet-music", "daw", "music-practice",
    )),
    ("navigation", "Navigation", "cat_name_navigation", (
        "navigation", "maps", "openstreetmap", "osm", "osmand", "organic-maps",
        "compass", "routing", "offline-maps",
    )),
    ("network-analyzer", "Network Analyzer", "cat_name_network_analyzer", (
        "network", "network-analyzer", "packet-capture", "pcap", "ping", "traceroute",
        "port-scanner", "nmap", "speedtest", "wifi-analyzer", "sniffer", "mitm",
    )),
    ("news", "News", "cat_name_news", (
        "news", "rss", "rss-reader", "feed", "atom", "freshrss", "miniflux", "newspaper",
    )),
    ("note", "Note", "cat_name_note", (
        "note", "notes", "note-taking", "notebook", "joplin", "obsidian", "logseq",
        "org-mode", "flashcards", "anki", "memo",
    )),
    ("online-media-player", "Online Media Player", "cat_name_online_media_player", (
        "streaming", "youtube", "twitch", "spotify", "piped", "invidious", "jellyfin",
        "subsonic", "navidrome", "iptv", "m3u8", "m3u8-player", "movies-streaming",
        "online-streaming", "dlna", "soundcloud", "bilibili", "bangumi", "anime",
    )),
    ("pass-wallet", "Pass Wallet", "cat_name_pass_wallet", (
        "pass-wallet", "pkpass", "boarding-pass", "loyalty-card", "catima", "qr-card",
    )),
    ("password-2fa", "Password & 2FA", "cat_name_fa", (
        "password", "password-manager", "keepass", "bitwarden", "vaultwarden", "2fa",
        "totp", "hotp", "otp", "authenticator", "passkey", "mfa",
    )),
    ("phone-sms", "Phone & SMS", "cat_name_phone_sms", (
        "phone-app", "dialer", "sms", "mms", "call-recorder", "caller-id",
        "spam-blocker", "call-blocker",
    )),
    ("podcast", "Podcast", "cat_name_podcast", (
        "podcast", "podcasts", "podcast-player", "podcast-manager", "podcasting20", "antennapod", "rss-podcast",
    )),
    ("public-transport", "Public Transport", "cat_name_public_transport", (
        "public-transport", "public-transportation", "public-transit", "transit",
        "transit-app", "transit-card", "transportation", "gtfs", "bus", "train",
        "metro", "subway", "railway", "commute", "公交", "交通卡",
    )),
    ("radio", "Radio", "cat_name_radio", (
        "radio", "fm-radio", "internet-radio", "webradio", "sdr", "dab",
    )),
    ("reading", "Reading", "cat_name_reading", (
        "reading", "reader", "book", "books", "wikipedia", "kiwix",
        "manga", "novel", "light-novel", "tachiyomi", "mihon", "audiobook", "audiobooks",
    )),
    ("recipe-manager", "Recipe Manager", "cat_name_recipe_manager", (
        "recipe", "recipes", "cooking", "mealie", "tandoor", "cookbook", "meal-planner",
    )),
    ("remote-controller", "Remote Controller", "cat_name_remote_controller", (
        "remote-control", "remote-controller", "remote-desktop", "ir-remote",
        "ssh", "vnc", "rdp", "home-assistant", "mqtt", "tv-remote", "kodi-remote", "adb-remote",
    )),
    ("science-education", "Science & Education", "cat_name_science_education", (
        "science", "education", "learning", "study", "flashcard", "flashcards", "anki",
        "math", "physics", "chemistry", "astronomy", "periodic-table", "language-learning",
    )),
    ("security", "Security", "cat_name_security", (
        "security", "privacy", "antivirus", "malware", "yubikey", "fido2", "audit",
        "cryptography", "zero-trust", "hardening",
    )),
    ("shopping-list", "Shopping List", "cat_name_shopping_list", (
        "shopping-list", "shopping list", "shoppinglist", "grocery-list",
        "grocery list", "grocery", "groceries",
    )),
    ("social-network", "Social Network", "cat_name_social_network", (
        "social", "social-network", "mastodon", "fediverse", "activitypub", "bluesky",
        "nostr", "pixelfed", "misskey",
    )),
    ("sports-health", "Sports & Health", "cat_name_sports_health", (
        "health", "sports", "fitness", "sleep", "pedometer", "step-counter", "heart-rate",
        "period-tracker", "medical", "nutrition", "calories",
    )),
    ("streaming-app", "Streaming App", "cat_name_streaming_app", (
        "streaming", "stream", "online-streaming", "movies-streaming", "stremio",
        "torrent-streaming", "cloudstream", "twitch", "iptv", "m3u8", "m3u8-player",
        "live-tv", "livestream", "cast", "hotstar", "primevideo", "anime", "bangumi", "danmaku",
    )),
    ("system", "System", "cat_name_system", (
        "system", "root-manager", "magisk", "kernelsu", "xposed", "lsposed", "device-info",
        "cpu", "logcat", "sysadmin", "automation", "accessibility",
    )),
    ("task", "Task", "cat_name_task", (
        "task", "tasks", "todo", "to-do", "kanban", "vikunja", "caldav-tasks", "reminder",
    )),
    ("text-editor", "Text Editor", "cat_name_text_editor", (
        "text-editor", "code-editor", "markdown-editor", "notepad", "vim", "neovim",
    )),
    ("theming", "Theming", "cat_name_theming", (
        "theme", "theming", "material-you", "monet", "substratum", "live-wallpaper",
        "home-widget", "kwgt", "klwp",
    )),
    ("time", "Time", "cat_name_time", (
        "time", "time-tracker", "timesheet", "stopwatch", "countdown", "timezone",
    )),
    ("tools", "Tools", "cat_name_tools", (
        "tool", "tools", "utility", "utilities", "qr", "qr-code", "barcode", "scanner", "ocr",
        "clipboard", "automation", "file-converter", "helper",
    )),
    ("translation-dictionary", "Translation & Dictionary", "cat_name_translation_dictionary", (
        "translator", "ai-translator", "offline-translator", "translation app", "translation-app",
        "live-translate", "game-translation", "comic-translation", "bilingual-subtitles",
        "dictionary", "dictionary-app", "offline-dictionary", "deepl", "libretranslate", "thesaurus",
    )),
    ("unit-converter", "Unit Converter", "cat_name_unit_convertor", (
        "unit-converter", "converter", "conversion", "units", "measurement",
    )),
    ("voice-video-chat", "Voice & Video Chat", "cat_name_voice_video_chat", (
        "video-call", "video call", "video calls", "video-calls",
        "voice-call", "voice call", "voice calls", "audio calls",
        "jitsi", "jitsi-meet", "voip", "sip", "sip-client", "linphone",
        "mumble", "voice-chat", "voice chat", "video-chat", "video chat",
        "conference", "conference-call",
    )),
    ("vpn", "VPN & Proxy", "cat_name_vpn", (
        "vpn", "proxy", "wireguard", "openvpn", "xray", "v2ray", "sing-box", "singbox",
        "clash", "mihomo", "nekobox", "shadowsocks", "tor", "orbot", "socks5", "tailscale", "amnezia",
    )),
    ("wallet", "Wallet", "cat_name_wallet", (
        "wallet", "crypto-wallet", "bitcoin-wallet", "ethereum", "monero", "nfc-wallet",
        "lightning", "web3",
    )),
    ("wallpaper", "Wallpaper", "cat_name_wallpaper", (
        "wallpaper", "wallpapers", "backgrounds", "unsplash", "muzei", "live-wallpaper", "livewallpaper",
    )),
    ("weather", "Weather", "cat_name_weather", (
        "weather", "forecast", "meteorology", "openweather", "radar", "air-quality",
    )),
    ("workout", "Workout", "cat_name_workout", (
        "workout", "exercise", "gym", "running", "cycling", "strava", "training",
        "calisthenics", "yoga", "hiit",
    )),
    ("writing", "Writing", "cat_name_writing", (
        "writing", "markdown", "writer", "blog", "story", "novel-writing", "journal",
    )),
    ("productivity", "Productivity", "cat_name_productivity", (
        "productivity", "workflow", "kanban", "pomodoro", "todo", "notes", "calendar",
        "file-manager", "launcher", "task-manager", "bookmarks",
    )),
    ("open-source", "Open Source", "cat_name_open_source", ()),
    ("trending", "Trending", "cat_name_trending", ()),
    ("new-releases", "New Releases", "cat_name_new_releases", ()),
)

_KEYWORD_PATTERNS: dict[str, re.Pattern] = {
    kw: re.compile(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])")
    for _, _, _, keywords in ANDROID_CATEGORIES
    for kw in keywords
}


def classify_repo(repo: dict, is_trending: bool = False, is_new_release: bool = False) -> list[str]:
    """Return matching functional category slugs for a repository."""
    topic_set = {t.lower() for t in (repo.get("topics") or [])}
    text = f"{repo.get('name') or ''} {repo.get('description') or ''}".lower()

    matched: list[str] = []
    for slug, _, _, keywords in ANDROID_CATEGORIES:
        if not keywords:
            continue
        # Game engines (e.g. Godot) mention "game engine", not playable games.
        if slug == "games" and "game engine" in text:
            continue
        # Headphone/AirPods companions belong in connectivity, not phone battery tools.
        if slug == "battery" and "airpods" in topic_set:
            continue
        # Remote desktop / call-recorder tools are not voice/video chat clients.
        if slug == "voice-video-chat" and ({"remote-desktop", "call-recorder"} & topic_set):
            continue
        # Security suites, vaults, and ML pipelines are not calculator apps.
        if slug == "calculator" and ({"cybersecurity", "file-vault", "computer-vision"} & topic_set):
            continue
        if topic_set.intersection(keywords) or any(_KEYWORD_PATTERNS[kw].search(text) for kw in keywords):
            matched.append(slug)

    if is_trending and "trending" not in matched:
        matched.append("trending")
    if is_new_release and "new-releases" not in matched:
        matched.append("new-releases")
    return matched


def _write_json(path: str, payload: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def _read_catalog_repos(path: str) -> Optional[dict]:
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_categories_catalog(catalog_dir: str, timestamp: Optional[str] = None) -> dict[str, int]:
    """
    Tag repos in `trending.json`, `new-releases.json`, and `most-popular.json`
    with `categories` and write all `catalog/categories/<slug>.json` files.
    """
    ts = timestamp or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    categories_dir = os.path.join(catalog_dir, "categories")
    os.makedirs(categories_dir, exist_ok=True)

    loaded: dict[str, dict] = {}
    for filename in ("trending.json", "new-releases.json", "most-popular.json"):
        data = _read_catalog_repos(os.path.join(catalog_dir, filename))
        if data:
            loaded[filename] = data

    trending_names = {r["fullName"] for r in loaded.get("trending.json", {}).get("repositories", []) if "fullName" in r}
    new_release_names = {r["fullName"] for r in loaded.get("new-releases.json", {}).get("repositories", []) if "fullName" in r}

    # Tag main catalog files and collect deduplicated repo pool (preserving highest star count)
    pool: dict[str, dict] = {}
    for filename, data in loaded.items():
        for repo in data.get("repositories", []):
            full_name = repo.get("fullName")
            repo["categories"] = classify_repo(
                repo,
                is_trending=(filename == "trending.json") or (full_name in trending_names),
                is_new_release=(filename == "new-releases.json") or (full_name in new_release_names),
            )
            if full_name and (
                full_name not in pool
                or repo.get("stargazersCount", 0) > pool[full_name].get("stargazersCount", 0)
            ):
                pool[full_name] = repo
        _write_json(os.path.join(catalog_dir, filename), data)

    trending_repos = loaded.get("trending.json", {}).get("repositories", [])
    new_release_repos = loaded.get("new-releases.json", {}).get("repositories", [])
    all_repos_sorted = sorted(pool.values(), key=lambda r: r.get("stargazersCount", 0), reverse=True)

    counts: dict[str, int] = {}
    for slug, display_name, string_key, _ in ANDROID_CATEGORIES:
        if slug in ("all", "open-source"):
            repos = list(all_repos_sorted)
        elif slug == "trending":
            repos = list(trending_repos)
        elif slug == "new-releases":
            repos = list(new_release_repos)
        else:
            repos = [r for r in all_repos_sorted if slug in r.get("categories", [])]

        payload = {
            "category": f"categories/{slug}",
            "slug": slug,
            "name": display_name,
            "stringKey": string_key,
            "platform": "android",
            "lastUpdated": ts,
            "totalCount": len(repos),
            "repositories": repos,
        }
        _write_json(os.path.join(categories_dir, f"{slug}.json"), payload)
        counts[slug] = len(repos)

    return counts


if __name__ == "__main__":
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    counts = build_categories_catalog(os.path.join(root, "catalog"))
    non_empty = sum(1 for c in counts.values() if c > 0)
    print(f"Generated {len(counts)} category files ({non_empty} non-empty, total pool: {counts.get('all', 0)} repos)")
