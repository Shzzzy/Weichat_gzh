import hashlib
import warnings
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError


class FileValidationError(ValueError):
    """上传文件未通过安全检查。"""


@dataclass(frozen=True, slots=True)
class ValidatedUpload:
    content: bytes
    original_name: str
    extension: str
    mime_type: str
    size_bytes: int
    sha256: str


_TYPE_BY_EXTENSION = {
    ".png": ("image/png", ".png"),
    ".jpg": ("image/jpeg", ".jpg"),
    ".jpeg": ("image/jpeg", ".jpg"),
    ".webp": ("image/webp", ".webp"),
    ".html": ("text/html", ".html"),
    ".htm": ("text/html", ".html"),
}


def validate_upload(
    *,
    content: bytes,
    original_name: str,
    declared_mime_type: str | None,
    max_bytes: int,
) -> ValidatedUpload:
    """校验扩展名、声明 MIME 和真实内容，并计算稳定哈希。"""
    if max_bytes <= 0:
        raise ValueError("max_bytes 必须大于零")
    if not content:
        raise FileValidationError("文件内容不能为空")
    if len(content) > max_bytes:
        raise FileValidationError(f"文件大小超过限制: {len(content)} > {max_bytes}")

    safe_name = _safe_original_name(original_name)
    extension = Path(safe_name).suffix.lower()
    type_definition = _TYPE_BY_EXTENSION.get(extension)
    if type_definition is None:
        raise FileValidationError(f"不支持的扩展名: {extension or '<无扩展名>'}")

    expected_mime, canonical_extension = type_definition
    actual_kind = _detect_content_kind(content)
    if actual_kind != expected_mime:
        if expected_mime == "text/html" and b"\x00" in content:
            raise FileValidationError("HTML 内容包含非法二进制数据")
        raise FileValidationError(f"扩展名与真实内容不匹配: {extension} -> {actual_kind}")

    if declared_mime_type:
        declared_mime = declared_mime_type.split(";", maxsplit=1)[0].strip().lower()
        if declared_mime != expected_mime:
            raise FileValidationError(
                f"声明 MIME 与真实内容不匹配: {declared_mime} -> {expected_mime}"
            )

    if expected_mime.startswith("image/"):
        _verify_image(content)
    else:
        _verify_html(content)

    return ValidatedUpload(
        content=content,
        original_name=safe_name,
        extension=canonical_extension,
        mime_type=expected_mime,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def _safe_original_name(original_name: str) -> str:
    safe_name = Path(original_name.replace("\\", "/")).name.strip()
    if not safe_name or safe_name in {".", ".."}:
        raise FileValidationError("文件名无效")
    if any(ord(char) < 32 for char in safe_name):
        raise FileValidationError("文件名包含控制字符")
    if len(safe_name) > 255:
        raise FileValidationError("文件名超过 255 个字符")
    return safe_name


def _detect_content_kind(content: bytes) -> str:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    if b"\x00" not in content:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            return "application/octet-stream"
        lowered = text.lstrip().lower()
        if lowered.startswith("<!doctype html") or lowered.startswith("<html"):
            return "text/html"
    return "application/octet-stream"


def _verify_image(content: bytes) -> None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(_bytes_reader(content)) as image:
                image.verify()
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        ValueError,
    ) as exc:
        raise FileValidationError("图片内容校验失败") from exc


def _verify_html(content: bytes) -> None:
    if b"\x00" in content:
        raise FileValidationError("HTML 内容包含非法二进制数据")
    try:
        content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FileValidationError("HTML 必须是 UTF-8 文本") from exc


def _bytes_reader(content: bytes) -> BytesIO:
    return BytesIO(content)
