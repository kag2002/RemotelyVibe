from __future__ import annotations

import time
from pathlib import Path

from remotelyvibe.utils import (
    chunk_text,
    extract_image_paths_from_text,
    find_new_or_modified_images,
    snapshot_images,
    strip_ansi,
)


def test_strip_ansi_and_crlf() -> None:
    raw = "\x1b[32mHello\x1b[0m\r\n\x1b]0;Title\x07World\r!"
    cleaned = strip_ansi(raw)
    assert cleaned == "Hello\nWorld\n!"


def test_chunk_text_preserves_content() -> None:
    text = "\n".join(f"line-{i:03d} " + ("x" * 30) for i in range(50))
    chunks = chunk_text(text, max_len=250)
    assert len(chunks) > 1
    assert all(len(c) <= 250 for c in chunks)
    reconstructed = "\n".join(chunks)
    assert "line-000" in reconstructed
    assert "line-049" in reconstructed


def test_snapshot_and_find_new_images(tmp_path: Path) -> None:
    existing = tmp_path / "existing.png"
    existing.write_bytes(b"old")
    ignored_dir = tmp_path / "node_modules"
    ignored_dir.mkdir()
    (ignored_dir / "ignored.png").write_bytes(b"ignored")

    before = snapshot_images(tmp_path)
    assert existing.resolve() in before
    assert all("node_modules" not in str(p) for p in before)

    time.sleep(0.02)
    created = tmp_path / "charts" / "plot.png"
    created.parent.mkdir()
    created.write_bytes(b"new-plot")

    inbox = tmp_path / ".remotelyvibe_inbox"
    inbox.mkdir()
    (inbox / "uploaded.jpg").write_bytes(b"inbox")

    diff = find_new_or_modified_images(before, tmp_path, limit=5)
    assert diff == [created.resolve()]


def test_extract_image_paths_from_text(tmp_path: Path) -> None:
    img = tmp_path / "result.webp"
    img.write_bytes(b"img")
    text = (
        f"Đã lưu biểu đồ tại `{img.name}`.\n"
        "Không tải https://example.com/remote.png hay missing.png."
    )
    found = extract_image_paths_from_text(text, tmp_path)
    assert found == [img.resolve()]
