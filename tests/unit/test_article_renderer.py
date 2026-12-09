from uuid import uuid4

from wechat_ops.rendering.renderer import (
    ArticleRenderer,
    RenderAsset,
    RenderAssetType,
    RenderRequest,
)


def _request(
    *,
    markdown_body: str,
    inline_assets: tuple[RenderAsset, ...] = (),
    title: str = "猫为什么总爱踩奶",
    summary: str = "从行为学角度理解猫咪踩奶。",
    disclosure: str = "本文不含商业推广。",
) -> RenderRequest:
    article_id = uuid4()
    version_id = uuid4()
    cover_id = uuid4()
    return RenderRequest(
        article_id=article_id,
        version_id=version_id,
        title=title,
        summary=summary,
        markdown_body=markdown_body,
        disclosure=disclosure,
        cover=RenderAsset(
            stored_file_id=cover_id,
            asset_type=RenderAssetType.COVER,
            url=(f"/api/articles/{article_id}/versions/{version_id}/assets/{cover_id}"),
            alt="猫咪踩奶封面",
        ),
        inline_assets=inline_assets,
    )


def test_renders_common_markdown_and_document_sections() -> None:
    html = ArticleRenderer().render(
        _request(
            markdown_body="""
## 常见原因

猫咪踩奶通常与**安全感**有关，并非单一疾病信号。

- 幼年哺乳记忆
- 柔软表面触感

> 如果频率突然改变，应结合其他行为观察。

```text
观察频率、场景和身体状态
```

| 行为 | 常见场景 |
| --- | --- |
| 踩奶 | 柔软毛毯 |
""",
        )
    )

    assert "<h1" in html
    assert "猫为什么总爱踩奶" in html
    assert "从行为学角度理解猫咪踩奶。" in html
    assert "<h2" in html and "常见原因" in html
    assert "<strong>" in html
    assert "<ul" in html and "<li" in html
    assert "<blockquote" in html
    assert "<pre" in html and "<code" in html
    assert "<table" in html and "<td" in html
    assert "本文不含商业推广。" in html
    assert "viewport" in html
    assert "<style>" in html


def test_renders_cover_and_inline_asset_images() -> None:
    inline_id = uuid4()
    article_id = uuid4()
    version_id = uuid4()
    inline = RenderAsset(
        stored_file_id=inline_id,
        asset_type=RenderAssetType.INLINE,
        url=f"/api/articles/{article_id}/versions/{version_id}/assets/{inline_id}",
        alt="猫咪踩奶示意图",
        caption="柔软表面对猫咪行为的影响",
    )
    request = _request(
        markdown_body=f"![{inline.alt}](asset:{inline_id})",
        inline_assets=(inline,),
    )

    html = ArticleRenderer().render(request)

    assert request.cover is not None
    assert request.cover.url in html
    assert inline.url in html
    assert "猫咪踩奶示意图" in html
    assert "柔软表面对猫咪行为的影响" in html
    assert "minio" not in html.lower()


def test_sanitizes_script_dangerous_tags_and_urls() -> None:
    html = ArticleRenderer().render(
        _request(
            markdown_body="""
<script>alert(1)</script>
<iframe src="https://evil.example"></iframe>
<div onclick="alert(2)">危险内容</div>
<a href="javascript:alert(3)">危险链接</a>
[安全链接](https://example.com)

<strong>应保留的正文</strong>
""",
        )
    )

    lowered = html.lower()
    assert "<script" not in lowered
    assert "<iframe" not in lowered
    assert "onclick" not in lowered
    assert "javascript:" not in lowered
    assert "<strong>" in lowered
    assert 'href="https://example.com"' in lowered


def test_removes_external_images_to_keep_private_storage_boundary() -> None:
    html = ArticleRenderer().render(
        _request(
            markdown_body="![外部图片](https://images.example.com/cat.png)",
        )
    )

    assert "images.example.com" not in html


def test_rendering_is_stable_for_same_content() -> None:
    request = _request(markdown_body="## 稳定输出\n\n同一内容。")
    renderer = ArticleRenderer()

    first = renderer.render(request)
    second = renderer.render(request)

    assert first == second


def test_different_article_content_is_isolated() -> None:
    renderer = ArticleRenderer()
    first = renderer.render(_request(markdown_body="## 第一篇\n\n正文 A"))
    second = renderer.render(
        _request(
            markdown_body="## 第二篇\n\n正文 B",
            title="另一篇文章",
            summary="不同摘要",
        )
    )

    assert "正文 A" in first and "正文 B" not in first
    assert "正文 B" in second and "正文 A" not in second
    assert "另一篇文章" in second and "另一篇文章" not in first
