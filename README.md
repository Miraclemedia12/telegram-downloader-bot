# telegram-downloader-bot

## Photos & slideshows

Photo posts are sent as albums (Telegram allows 10 pictures per album, so longer slideshows
arrive as several albums, in order). While the pictures are being fetched the chat shows
"sending photo..." and a small "📸 Sending N photos..." message that disappears when done.

| Platform  | How photos are fetched (in order) |
|-----------|-----------------------------------|
| TikTok    | TikWM API -> TikTok page reader -> yt-dlp -> yt-dlp (browser mode) -> gallery-dl |
| Snapchat  | Snapchat page reader -> yt-dlp -> yt-dlp (browser mode) -> gallery-dl -> page video |
| Instagram | yt-dlp -> gallery-dl -> public embed page |
| Facebook  | yt-dlp -> gallery-dl -> page preview picture |
| X/Twitter | yt-dlp -> FxTwitter API -> gallery-dl |
| Pinterest | RapidAPI -> yt-dlp -> gallery-dl |

### Instagram / Facebook note
Instagram (and sometimes Facebook) block anonymous requests coming from server/datacenter IPs.
For reliable Instagram carousels, put a cookie export (Netscape `cookies.txt` format) from a
logged-in account in the `YOUTUBE_COOKIES` environment variable. The same `cookies.txt` is used by
yt-dlp and gallery-dl, and it can contain cookies for several sites at once.

### Environment variables
`BOT_TOKEN`, `ADMIN_ID`, `CHANNEL_ID`, `RAPIDAPI_KEY`, `YOUTUBE_COOKIES` (optional), `PORT` (optional)


### Why a link used to be called "incorrect"
Every engine that failed ended in the same "incorrect link" message, even when the link was fine (the platform had just
blocked the server). Now the bot tries every engine first, and if all of them fail it says the link looks fine and asks
the user to retry. The admin (`ADMIN_ID`) receives the link plus what each engine answered, so the real cause is visible.

### Other behaviour
* Videos over Telegram's 50 MB limit are compressed with ffmpeg (installed by the Dockerfile) instead of failing.
* If Telegram refuses a file as a "video", it is sent as a document so the user still gets it.
* On every start the bot upgrades yt-dlp and gallery-dl (set `AUTO_UPDATE_TOOLS=0` to disable). If TikTok or Snapchat
  stop working one day, simply restart the Render service.
