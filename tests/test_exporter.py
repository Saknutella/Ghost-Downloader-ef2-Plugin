from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ef2_pack.exporter import (
    exportTasksToEf2File,
    exportTasksToEf2Text,
    exportTasksToEf2Uris,
    extractEntriesFromTask,
    isTaskExportable,
)
from ef2_pack.parser import parseEf2Bytes, parseEf2Text, parseEf2Uri


class TestEf2Exporter(unittest.TestCase):
    def test_extract_http_task_filters_default_noise_and_decodes_basic_auth(self) -> None:
        basicToken = base64.b64encode(b"alice:s3cr3t").decode("ascii")
        step = SimpleNamespace(
            url="https://store1.gofile.io/download/web/1/pack.zip",
            headers={
                "accept-encoding": "deflate, br, gzip",
                "accept-language": "zh-CN,zh;q=0.9",
                "sec-fetch-dest": "document",
                "cookie": "accountToken=real_token",
                "referer": "https://gofile.io/",
                "authorization": f"Basic {basicToken}",
                "X-Custom": "hello",
            },
            userAgent="CustomUA/3.0",
            outputPath="/downloads/pack.zip",
        )
        task = SimpleNamespace(
            packId="http",
            name="pack.zip",
            url=step.url,
            outputFolder=Path("/downloads"),
            files=None,
            steps=[step],
        )

        entries = extractEntriesFromTask(task)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.url, step.url)
        self.assertEqual(entry.cookie, "accountToken=real_token")
        self.assertEqual(entry.referer, "https://gofile.io/")
        self.assertEqual(entry.userAgent, "CustomUA/3.0")
        self.assertEqual(entry.username, "alice")
        self.assertEqual(entry.password, "s3cr3t")
        self.assertEqual(entry.extraHeaders, {"X-Custom": "hello"})

    def test_extract_http_task_skips_dummy_down_ip_cookie(self) -> None:
        step = SimpleNamespace(
            url="https://example.com/plain.iso",
            headers={"cookie": "down_ip=1", "accept-encoding": "gzip"},
            userAgent="",
            outputPath="/downloads/plain.iso",
        )
        task = SimpleNamespace(
            packId="http",
            name="plain.iso",
            url=step.url,
            outputFolder=Path("/downloads"),
            files=None,
            steps=[step],
        )
        entries = extractEntriesFromTask(task)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].cookie, "")
        self.assertEqual(entries[0].extraHeaders, {})

    def test_extract_multifile_batch_task_respects_selection(self) -> None:
        files = [
            SimpleNamespace(
                index=0,
                relativePath="a.zip",
                selected=True,
                url="https://example.com/a.zip",
                headers={"cookie": "c=1"},
                userAgent="UA1",
                username="",
                password="",
                postdata="",
                description="first",
            ),
            SimpleNamespace(
                index=1,
                relativePath="b.zip",
                selected=False,
                url="https://example.com/b.zip",
                headers={"cookie": "c=2"},
                userAgent="UA2",
                username="",
                password="",
                postdata="",
                description="second",
            ),
        ]
        task = SimpleNamespace(
            packId="ef2",
            name="batch",
            url="/tmp/batch.ef2",
            outputFolder=Path("/downloads"),
            files=files,
            steps=[],
        )

        selectedEntries = extractEntriesFromTask(task, onlySelected=True)
        self.assertEqual([e.url for e in selectedEntries], ["https://example.com/a.zip"])
        self.assertEqual(selectedEntries[0].description, "first")

        allEntries = extractEntriesFromTask(task, onlySelected=False)
        self.assertEqual([e.url for e in allEntries], ["https://example.com/a.zip", "https://example.com/b.zip"])

    def test_extract_ftp_task(self) -> None:
        task = SimpleNamespace(
            packId="ftp",
            name="pub",
            url="ftp://ftp.example.com/pub/",
            outputFolder=Path("/downloads"),
            connectionInfo=SimpleNamespace(
                scheme="ftps",
                host="ftp.example.com",
                port=990,
                hasPort=True,
                username="dev",
                password="pwd",
            ),
            files=[
                SimpleNamespace(index=0, selected=True, remotePath="/pub/a.tar.gz", relativePath="a.tar.gz"),
                SimpleNamespace(index=1, selected=False, remotePath="/pub/b.tar.gz", relativePath="b.tar.gz"),
            ],
            steps=[],
        )
        entries = extractEntriesFromTask(task, onlySelected=True)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].url, "ftps://ftp.example.com:990/pub/a.tar.gz")
        self.assertEqual(entries[0].username, "dev")
        self.assertEqual(entries[0].password, "pwd")

    def test_skip_non_http_tasks_and_file_roundtrip(self) -> None:
        httpTask = SimpleNamespace(
            packId="http",
            name="movie.mkv",
            url="https://cdn.example.com/movie.mkv",
            outputFolder=Path("/downloads"),
            files=None,
            steps=[
                SimpleNamespace(
                    url="https://cdn.example.com/movie.mkv",
                    headers={"cookie": "sid=xyz", "referer": "https://cdn.example.com/"},
                    userAgent="",
                    outputPath="/downloads/movie.mkv",
                )
            ],
        )
        btTask = SimpleNamespace(
            packId="bt",
            name="ubuntu.iso",
            url="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
            outputFolder=Path("/downloads"),
            files=[],
            steps=[],
        )

        self.assertTrue(isTaskExportable(httpTask))
        self.assertFalse(isTaskExportable(btTask))

        text, count, skipped = exportTasksToEf2Text([httpTask, btTask])
        self.assertEqual((count, skipped), (1, 1))
        self.assertEqual(parseEf2Text(text)[0].cookie, "sid=xyz")

        with tempfile.TemporaryDirectory() as tmp:
            outFile = Path(tmp) / "exported.ef2"
            fileCount, fileSkipped = exportTasksToEf2File([httpTask, btTask], outFile, encoding="utf-8")
            self.assertEqual((fileCount, fileSkipped), (1, 1))
            reparsed = parseEf2Bytes(outFile.read_bytes())
            self.assertEqual(len(reparsed), 1)
            self.assertEqual(reparsed[0].url, "https://cdn.example.com/movie.mkv")
            self.assertEqual(reparsed[0].referer, "https://cdn.example.com/")

        uris, uriSkipped = exportTasksToEf2Uris([httpTask, btTask])
        self.assertEqual((len(uris), uriSkipped), (1, 1))
        uriEntries = parseEf2Uri(uris[0])
        self.assertEqual(uriEntries[0].url, "https://cdn.example.com/movie.mkv")
        self.assertEqual(uriEntries[0].cookie, "sid=xyz")


if __name__ == "__main__":
    unittest.main()
