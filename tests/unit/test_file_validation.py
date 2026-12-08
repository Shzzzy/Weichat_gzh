import hashlib
import io

import pytest
from PIL import Image

from wechat_ops.storage.validation import FileValidationError, validate_upload


def _png_bytes(width: int = 8, height: int = 8) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (40, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_valid_png_uses_canonical_mime_extension_and_sha256() -> None:
    content = _png_bytes()

    validated = validate_upload(
        content=content,
        original_name="封面.PNG",
        declared_mime_type="image/png",
        max_bytes=1024 * 1024,
    )

    assert validated.mime_type == "image/png"
    assert validated.extension == ".png"
    assert validated.original_name == "封面.PNG"
    assert validated.size_bytes == len(content)
    assert validated.sha256 == hashlib.sha256(content).hexdigest()


def test_rejects_extension_that_does_not_match_actual_content() -> None:
    with pytest.raises(FileValidationError, match="扩展名"):
        validate_upload(
            content=_png_bytes(),
            original_name="伪装.jpg",
            declared_mime_type=None,
            max_bytes=1024 * 1024,
        )


def test_rejects_declared_mime_that_does_not_match_actual_content() -> None:
    with pytest.raises(FileValidationError, match="MIME"):
        validate_upload(
            content=_png_bytes(),
            original_name="真实.png",
            declared_mime_type="image/jpeg",
            max_bytes=1024 * 1024,
        )


def test_rejects_file_above_size_limit() -> None:
    content = _png_bytes()

    with pytest.raises(FileValidationError, match="大小"):
        validate_upload(
            content=content,
            original_name="封面.png",
            declared_mime_type="image/png",
            max_bytes=len(content) - 1,
        )


def test_rejects_fake_image_payload() -> None:
    with pytest.raises(FileValidationError, match="图片内容"):
        validate_upload(
            content=b"\x89PNG\r\n\x1a\nnot-a-real-image",
            original_name="伪造.png",
            declared_mime_type="image/png",
            max_bytes=1024 * 1024,
        )


def test_accepts_utf8_html_without_trusting_its_content() -> None:
    content = b"<!doctype html><html><body><script>alert(1)</script></body></html>"

    validated = validate_upload(
        content=content,
        original_name="来源.html",
        declared_mime_type="text/html; charset=utf-8",
        max_bytes=1024 * 1024,
    )

    assert validated.mime_type == "text/html"
    assert validated.extension == ".html"
    assert validated.sha256 == hashlib.sha256(content).hexdigest()


def test_rejects_binary_content_with_html_extension() -> None:
    with pytest.raises(FileValidationError, match="HTML"):
        validate_upload(
            content=b"\x00\x01\x02binary",
            original_name="伪造.html",
            declared_mime_type="text/html",
            max_bytes=1024 * 1024,
        )
