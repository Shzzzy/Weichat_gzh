"""文件存储与文件生命周期服务。"""

from wechat_ops.storage.base import (
    BucketSecurityError,
    FileInUseError,
    ObjectMetadata,
    ObjectNotFoundError,
    ObjectStorage,
    StorageCompensationError,
    StorageError,
)
from wechat_ops.storage.validation import FileValidationError, ValidatedUpload, validate_upload

__all__ = [
    "FileValidationError",
    "FileInUseError",
    "BucketSecurityError",
    "ObjectMetadata",
    "ObjectNotFoundError",
    "ObjectStorage",
    "StorageCompensationError",
    "StorageError",
    "ValidatedUpload",
    "validate_upload",
]
