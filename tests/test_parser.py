from __future__ import annotations

import base64
import unittest

from ef2_pack.parser import (
    CRLF,
    Ef2Entry,
    decodeEf2Bytes,
    encodeEf2Bytes,
    encodeEf2Uri,
    isEf2Uri,
    parseEf2Bytes,
    parseEf2Input,
    parseEf2Text,
    parseEf2Uri,
    serializeEf2Entries,
)


class TestEf2TextParser(unittest.TestCase):
    def test_parse_gofile_enhanced_output(self) -> None:
        raw = (
            f"<{CRLF}"
            f"https://store1.gofile.io/download/web/abc/archive1.zip{CRLF}"
            f"cookie: accountToken=tok_12345; theme=dark{CRLF}"
            f">{CRLF}"
            f"<{CRLF}"
            f"https://store2.gofile.io/download/web/def/archive2.zip{CRLF}"
            f"cookie: accountToken=tok_12345; theme=dark{CRLF}"
            f">{CRLF}"
        )
        entries = parseEf2Text(raw)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].url, "https://store1.gofile.io/download/web/abc/archive1.zip")
        self.assertEqual(entries[0].cookie, "accountToken=tok_12345; theme=dark")
        self.assertEqual(entries[0].displayName(0), "archive1.zip")
        self.assertEqual(entries[1].url, "https://store2.gofile.io/download/web/def/archive2.zip")

    def test_parse_full_idm_fields_and_variants(self) -> None:
        text = """
        < https://cdn.example.com/files/video.mp4
        Referer: https://example.com/watch?v=1
        User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)
        Cookie: a=1; arrow=x>y
        username: alice
        password: p@ss:word
        postdata: token=abc&mode=1
        description: Full HD Video
        filename: 01 - Episode.mp4
        X-Custom-Token: secret-42
        >

        <
        url: ftp://files.example.org:2121/pub/readme.txt
        username: ftpuser
        password: ftppass
        >
        """
        entries = parseEf2Text(text)
        self.assertEqual(len(entries), 2)

        first = entries[0]
        self.assertEqual(first.url, "https://cdn.example.com/files/video.mp4")
        self.assertEqual(first.referer, "https://example.com/watch?v=1")
        self.assertEqual(first.userAgent, "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
        self.assertEqual(first.cookie, "a=1; arrow=x>y")
        self.assertEqual(first.username, "alice")
        self.assertEqual(first.password, "p@ss:word")
        self.assertEqual(first.postdata, "token=abc&mode=1")
        self.assertEqual(first.description, "Full HD Video")
        self.assertEqual(first.filename, "01 - Episode.mp4")
        self.assertEqual(first.extraHeaders, {"X-Custom-Token": "secret-42"})

        second = entries[1]
        self.assertEqual(second.url, "ftp://files.example.org:2121/pub/readme.txt")
        self.assertEqual(second.effectiveUrl(), "ftp://ftpuser:ftppass@files.example.org:2121/pub/readme.txt")

    def test_decode_utf8_bom_utf16_and_gb18030(self) -> None:
        sample = "<\r\nhttps://example.com/test.zip\r\ndescription: 中文描述测试\r\n>\r\n"
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "gb18030"):
            with self.subTest(encoding=encoding):
                raw = sample.encode(encoding)
                self.assertIn("中文描述测试", decodeEf2Bytes(raw))
                entries = parseEf2Bytes(raw)
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0].description, "中文描述测试")

    def test_build_headers_overrides_default_case_insensitively(self) -> None:
        entry = Ef2Entry(
            url="https://example.com/file.bin",
            cookie="session=real_token",
            referer="https://example.com/",
            userAgent="CustomUA/2.0",
            username="bob",
            password="pw",
            extraHeaders={"X-Test": "1"},
        )
        base = {
            "Cookie": "down_ip=1",
            "Referer": "https://old.example/",
            "Accept-Language": "zh-CN",
        }
        headers = entry.buildHeaders(base)
        lowered = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(lowered["cookie"], "session=real_token")
        self.assertEqual(lowered["referer"], "https://example.com/")
        self.assertEqual(lowered["user-agent"], "CustomUA/2.0")
        self.assertEqual(lowered["x-test"], "1")
        self.assertEqual(lowered["accept-language"], "zh-CN")
        expectedBasic = base64.b64encode(b"bob:pw").decode("ascii")
        self.assertEqual(lowered["authorization"], f"Basic {expectedBasic}")
        # Ensure no duplicate cookie keys differing only in case
        self.assertEqual(sum(1 for k in headers if k.lower() == "cookie"), 1)

    def test_serialize_roundtrip_and_sanitization(self) -> None:
        entries = [
            Ef2Entry(
                url="https://example.com/a.zip",
                cookie="a=1\r\n>\r\n<\r\nhttps://evil.com/x",
                referer="https://example.com/ref",
                userAgent="TestAgent/1.0",
                filename="custom.zip",
            )
        ]
        serialized = serializeEf2Entries(entries, includeExtraHeaders=True, includeFilename=True)
        self.assertIn(CRLF, serialized)
        reparsed = parseEf2Text(serialized)
        self.assertEqual(len(reparsed), 1)
        self.assertEqual(reparsed[0].url, "https://example.com/a.zip")
        self.assertEqual(reparsed[0].filename, "custom.zip")
        self.assertNotIn("\n", reparsed[0].cookie)

        gbBytes = encodeEf2Bytes(
            [Ef2Entry(url="https://example.com/中文.zip", description="测试")],
            encoding="gb18030",
        )
        self.assertEqual(parseEf2Bytes(gbBytes)[0].description, "测试")


class TestEf2UriParser(unittest.TestCase):
    def test_parse_motoori_kashin_cli_uri_with_windows_path(self) -> None:
        cmd = (
            '-u https://upos.bilivideo.com/v.m4s '
            '-r https://www.bilibili.com/video/BV1xx '
            '-a "Mozilla/5.0 Bilibili/1.0" '
            '-c "SESSDATA=abc; bili_jct=xyz" '
            r'-o "F:\下载\B站视频" '
            '-s "测试视频 01.mp4" -f -q'
        )
        uri = "ef2://" + base64.b64encode(cmd.encode("utf-8")).decode("ascii")
        self.assertTrue(isEf2Uri(uri))

        entries = parseEf2Uri(uri)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.url, "https://upos.bilivideo.com/v.m4s")
        self.assertEqual(entry.referer, "https://www.bilibili.com/video/BV1xx")
        self.assertEqual(entry.userAgent, "Mozilla/5.0 Bilibili/1.0")
        self.assertEqual(entry.cookie, "SESSDATA=abc; bili_jct=xyz")
        self.assertEqual(entry.outputFolder, r"F:\下载\B站视频")
        self.assertEqual(entry.filename, "测试视频 01.mp4")

    def test_parse_uri_wrapping_ef2_blocks(self) -> None:
        block = "<\r\nhttps://example.com/1.bin\r\ncookie: k=1\r\n>\r\n<\r\nhttps://example.com/2.bin\r\n>\r\n"
        payload = base64.urlsafe_b64encode(block.encode("utf-8")).decode("ascii").rstrip("=")
        entries = parseEf2Uri(f"ef2://{payload}")
        self.assertEqual([e.url for e in entries], ["https://example.com/1.bin", "https://example.com/2.bin"])

    def test_encode_and_parse_uri_roundtrip(self) -> None:
        original = Ef2Entry(
            url="https://example.com/file.zip",
            referer="https://example.com/page",
            userAgent="GhostAgent/4.7 (Linux)",
            cookie='sid="quoted"; token=123',
            filename="My Archive.zip",
            username="u1",
            password="p1",
            extraHeaders={"X-API-Key": "k-999"},
        )
        uri = encodeEf2Uri(original)
        self.assertTrue(uri.startswith("ef2://"))
        decoded = parseEf2Uri(uri)
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0].url, original.url)
        self.assertEqual(decoded[0].referer, original.referer)
        self.assertEqual(decoded[0].userAgent, original.userAgent)
        self.assertEqual(decoded[0].cookie, original.cookie)
        self.assertEqual(decoded[0].filename, original.filename)
        self.assertEqual(decoded[0].username, original.username)
        self.assertEqual(decoded[0].password, original.password)
        self.assertEqual(decoded[0].extraHeaders, {"X-API-Key": "k-999"})

    def test_reject_websocket_control_uri(self) -> None:
        with self.assertRaises(ValueError):
            parseEf2Uri("ef2://websocket:12345")

    def test_parse_mixed_clipboard_input(self) -> None:
        uri = encodeEf2Uri(Ef2Entry(url="https://example.com/from_uri.zip"))
        text = f"<\nhttps://example.com/from_block.zip\n>\n{uri}\n"
        entries = parseEf2Input(text)
        self.assertEqual(
            [e.url for e in entries],
            ["https://example.com/from_block.zip", "https://example.com/from_uri.zip"],
        )


if __name__ == "__main__":
    unittest.main()
