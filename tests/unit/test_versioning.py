from dataclasses import replace

import pytest

from wechat_ops.domain.versioning import (
    ArticleSnapshot,
    compute_render_hash,
    compute_snapshot_hash,
)


def _snapshot() -> ArticleSnapshot:
    return ArticleSnapshot(
        title="为什么猫会踩奶",
        summary="从行为学和早期经历解释踩奶。",
        markdown_body="# 为什么猫会踩奶\n\n正文。",
        disclosure="本文不含商业推广。",
        image_hashes=("a" * 64, "b" * 64),
        source_snapshot_hashes=("c" * 64, "d" * 64),
    )


def test_snapshot_hash_is_stable_and_reproducible() -> None:
    first = compute_snapshot_hash(_snapshot())
    second = compute_snapshot_hash(_snapshot())

    assert first == second
    assert len(first) == 64
    assert first == first.lower()


@pytest.mark.parametrize(
    "changes",
    [
        {"title": "另一个标题"},
        {"summary": "另一个摘要"},
        {"markdown_body": "# 另一个正文"},
        {"disclosure": "本文包含推广关系。"},
        {"image_hashes": ("b" * 64, "a" * 64)},
        {"source_snapshot_hashes": ("d" * 64, "c" * 64)},
    ],
)
def test_snapshot_hash_covers_every_required_component(
    changes: dict[str, object],
) -> None:
    original = _snapshot()
    changed = replace(original, **changes)

    assert compute_snapshot_hash(original) != compute_snapshot_hash(changed)


def test_render_hash_changes_with_html_or_renderer_version() -> None:
    original = compute_render_hash("<p>正文</p>", "renderer-v1")

    assert original != compute_render_hash("<p>正文。</p>", "renderer-v1")
    assert original != compute_render_hash("<p>正文</p>", "renderer-v2")
    assert original == compute_render_hash("<p>正文</p>", "renderer-v1")

