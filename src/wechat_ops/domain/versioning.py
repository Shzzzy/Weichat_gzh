import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Final

_SNAPSHOT_SCHEMA_VERSION: Final[str] = "article-snapshot-v1"
_RENDER_SCHEMA_VERSION: Final[str] = "article-render-v1"


@dataclass(frozen=True, slots=True)
class ArticleSnapshot:
    title: str
    summary: str
    markdown_body: str
    disclosure: str
    image_hashes: tuple[str, ...]
    source_snapshot_hashes: tuple[str, ...]


def _canonical_hash(payload: dict[str, object]) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_snapshot_hash(snapshot: ArticleSnapshot) -> str:
    return _canonical_hash(
        {
            "schema_version": _SNAPSHOT_SCHEMA_VERSION,
            **asdict(snapshot),
        }
    )


def compute_render_hash(rendered_html: str, renderer_version: str) -> str:
    return _canonical_hash(
        {
            "schema_version": _RENDER_SCHEMA_VERSION,
            "rendered_html": rendered_html,
            "renderer_version": renderer_version,
        }
    )

