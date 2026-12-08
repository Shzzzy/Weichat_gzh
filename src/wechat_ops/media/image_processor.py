import hashlib
import io
import warnings
from dataclasses import dataclass
from typing import Literal

from PIL import Image, ImageOps, UnidentifiedImageError


class ImageProcessingError(ValueError):
    """图片不安全、损坏或不符合处理限制。"""


@dataclass(frozen=True, slots=True)
class ImageInfo:
    format: str
    mime_type: str
    extension: str
    width: int
    height: int
    mode: str


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    content: bytes
    format: str
    mime_type: str
    extension: str
    width: int
    height: int
    size_bytes: int
    sha256: str
    source_sha256: str
    metadata_removed: bool = True


_FORMAT_INFO: dict[str, tuple[str, str]] = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
}


class ImageProcessor:
    """在受限资源边界内解码、压缩图片并移除隐私元数据。"""

    def __init__(
        self,
        *,
        max_pixels: int = 40_000_000,
        max_side: int = 12_000,
        max_input_bytes: int = 20 * 1024 * 1024,
        max_output_bytes: int = 10 * 1024 * 1024,
        max_width: int = 2048,
        max_height: int = 20_000,
        jpeg_quality: int = 85,
    ) -> None:
        if (
            min(
                max_pixels,
                max_side,
                max_input_bytes,
                max_output_bytes,
                max_width,
                max_height,
            )
            <= 0
        ):
            raise ValueError("图片处理限制必须大于零")
        if not 1 <= jpeg_quality <= 95:
            raise ValueError("jpeg_quality 必须在 1 到 95 之间")
        self._max_pixels = max_pixels
        self._max_side = max_side
        self._max_input_bytes = max_input_bytes
        self._max_output_bytes = max_output_bytes
        self._max_width = max_width
        self._max_height = max_height
        self._jpeg_quality = jpeg_quality

    def inspect(self, content: bytes) -> ImageInfo:
        """只读取图片头部并校验像素预算，不执行完整像素解码。"""
        self._validate_input_size(content)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(content)) as image:
                    self._validate_dimensions(image.width, image.height)
                    image_format = (image.format or "").upper()
                    info = _FORMAT_INFO.get(image_format)
                    if info is None:
                        raise ImageProcessingError(f"不支持的图片格式: {image_format or '未知'}")
                    mime_type, extension = info
                    return ImageInfo(
                        format=image_format,
                        mime_type=mime_type,
                        extension=extension,
                        width=image.width,
                        height=image.height,
                        mode=image.mode,
                    )
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ImageProcessingError("图片像素数量超过安全限制") from exc
        except ImageProcessingError:
            raise
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise ImageProcessingError("图片内容无效或已损坏") from exc

    def process(
        self,
        content: bytes,
        *,
        target_format: Literal["PNG", "JPEG", "WEBP"] | None = None,
    ) -> ProcessedImage:
        """按最长边限制缩放，重编码并生成不含 EXIF 的新图片。"""
        source_info = self.inspect(content)
        output_format = target_format or source_info.format
        if output_format not in _FORMAT_INFO:
            raise ImageProcessingError(f"不支持的输出格式: {output_format}")

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(content)) as opened:
                    self._validate_dimensions(opened.width, opened.height)
                    oriented = ImageOps.exif_transpose(opened)
                    oriented.thumbnail(
                        (self._max_width, self._max_height),
                        Image.Resampling.LANCZOS,
                    )
                    clean = self._clean_copy(oriented, output_format)
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ImageProcessingError("图片像素数量超过安全限制") from exc
        except ImageProcessingError:
            raise
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise ImageProcessingError("图片解码或重新编码失败") from exc

        output = io.BytesIO()
        save_options: dict[str, object] = {}
        if output_format == "JPEG":
            save_options.update(
                quality=self._jpeg_quality,
                optimize=True,
                progressive=True,
            )
        elif output_format == "PNG":
            save_options.update(optimize=True, compress_level=9)
        elif output_format == "WEBP":
            save_options.update(quality=self._jpeg_quality, method=6)
        clean.save(output, format=output_format, **save_options)
        rendered = output.getvalue()
        if len(rendered) > self._max_output_bytes:
            raise ImageProcessingError("处理后的图片大小超过限制")

        mime_type, extension = _FORMAT_INFO[output_format]
        return ProcessedImage(
            content=rendered,
            format=output_format,
            mime_type=mime_type,
            extension=extension,
            width=clean.width,
            height=clean.height,
            size_bytes=len(rendered),
            sha256=hashlib.sha256(rendered).hexdigest(),
            source_sha256=hashlib.sha256(content).hexdigest(),
        )

    def _validate_input_size(self, content: bytes) -> None:
        if not content:
            raise ImageProcessingError("图片内容不能为空")
        if len(content) > self._max_input_bytes:
            raise ImageProcessingError("输入图片大小超过限制")

    def _validate_dimensions(self, width: int, height: int) -> None:
        if width <= 0 or height <= 0:
            raise ImageProcessingError("图片尺寸无效")
        if width > self._max_side or height > self._max_side:
            raise ImageProcessingError("图片边长超过安全限制")
        if width * height > self._max_pixels:
            raise ImageProcessingError("图片像素数量超过安全限制")

    def _clean_copy(self, image: Image.Image, output_format: str) -> Image.Image:
        if output_format == "JPEG":
            if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.getchannel("A"))
                return background
            return image.convert("RGB")

        if image.mode not in {"RGB", "RGBA"}:
            return image.convert("RGBA" if "A" in image.getbands() else "RGB")
        return image.copy()
