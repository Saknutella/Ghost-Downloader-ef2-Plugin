<div align="center">

<img src="assets/icon.png" width="96" alt="IDM EF2 Pack" />

# IDM EF2 Pack (`ef2_pack`)

Import and export IDM `.ef2` batch files and `ef2://` links in [Ghost Downloader 3](https://github.com/XiaoYouChR/Ghost-Downloader-3).

Requires Ghost Downloader 3 v4.7.0+ (`http_pack`).

</div>

## Features

- **Import `.ef2` files**: drag & drop, New Task -> Import File, `.ef2` file association, or online `.ef2` URLs.
- **`ef2://` links**: parses `ef2://<base64>` URIs with clipboard monitoring and URL scheme support.
- **Preserve headers**: keeps `Cookie`, `Referer`, `User-Agent`, HTTP Basic Auth (`username` / `password`), and custom headers.
- **Batch or split import**: multi-link `.ef2` files open as selectable multi-file tasks, or can be split into separate tasks from the **IDM EF2** sidebar page.
- **Export tasks**: export HTTP/FTP tasks to `.ef2` files (`UTF-8` / `UTF-8 BOM` / `GB18030`), `.ef2` text, or `ef2://` links.

## Install

- **Market**: search and install `ef2_pack` in Ghost Downloader's Feature Market.
- **Local ZIP**: download `ef2_pack-*.zip` from [Releases](https://github.com/Saknutella/Ghost-Downloader-ef2-Plugin/releases) and install it via **Feature Market -> Installed -> Install from local**, then restart.

## Format Example

```text
<
https://example.com/file.zip
cookie: token=xxx
referer: https://example.com/
User-Agent: Mozilla/5.0
>
```

## Disclaimer

Independent community plugin, not affiliated with Tonec Inc. (Internet Download Manager / IDM) or the Ghost Downloader team. Only handles `.ef2` / `ef2://` format parsing and export.

## License

[GPL v3.0](LICENSE)
