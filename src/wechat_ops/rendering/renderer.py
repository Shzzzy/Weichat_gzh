import html
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

import bleach
import markdown
from bs4 import BeautifulSoup, Tag

RENDERER_VERSION = "wechat-renderer-v1"


class RenderAssetType(StrEnum):
    COVER = "cover"
    INLINE = "inline"


@dataclass(frozen=True, slots=True)
class RenderAsset:
    stored_file_id: UUID
    asset_type: RenderAssetType
    url: str
    alt: str = ""
    caption: str = ""


@dataclass(frozen=True, slots=True)
class RenderRequest:
    article_id: UUID
    version_id: UUID
    title: str
    summary: str
    markdown_body: str
    disclosure: str
    cover: RenderAsset | None
    inline_assets: tuple[RenderAsset, ...] = ()


_ALLOWED_TAGS = {
    "a",
    "blockquote",
    "br",
    "code",
    "del",
    "div",
    "em",
    "figcaption",
    "figure",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "s",
    "span",
    "strong",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "ul",
}

_ALLOWED_ATTRIBUTES: dict[str, list[str]] = {
    "a": ["href", "title"],
    "code": ["class"],
    "img": ["alt", "height", "src", "title", "width"],
    "td": ["colspan", "rowspan"],
    "th": ["colspan", "rowspan"],
}

_STYLE_BY_TAG = {
    "p": "margin:0 0 1.25em;line-height:1.9;letter-spacing:.02em;",
    "h1": "margin:1.6em 0 .7em;font-size:1.75em;line-height:1.3;",
    "h2": "margin:1.8em 0 .8em;font-size:1.4em;line-height:1.35;",
    "h3": "margin:1.6em 0 .7em;font-size:1.2em;line-height:1.4;",
    "blockquote": (
        "margin:1.5em 0;padding:.9em 1.1em;border-left:4px solid #8a9b72;"
        "background:#f2f0e8;color:#475044;"
    ),
    "ul": "margin:0 0 1.25em 1.35em;padding:0;",
    "ol": "margin:0 0 1.25em 1.35em;padding:0;",
    "li": "margin:.42em 0;line-height:1.85;",
    "pre": (
        "margin:1.4em 0;padding:1em;overflow-x:auto;border-radius:8px;"
        "background:#252a26;color:#f5f1e8;"
    ),
    "code": ("font-family:'SFMono-Regular',Consolas,'Liberation Mono',monospace;font-size:.9em;"),
    "table": ("width:100%;margin:1.5em 0;border-collapse:collapse;font-size:.94em;"),
    "th": ("padding:.7em .6em;border:1px solid #d9d5c9;background:#efede4;text-align:left;"),
    "td": "padding:.7em .6em;border:1px solid #d9d5c9;vertical-align:top;",
    "a": "color:#426b4f;text-decoration:none;border-bottom:1px solid #a6bfa9;",
    "img": ("display:block;max-width:100%;height:auto;margin:1.4em auto;border-radius:8px;"),
    "hr": "margin:2.2em 0;border:0;border-top:1px solid #ddd8ca;",
}

_DOCUMENT_CSS = """
:root{color-scheme:light;--paper:#fbfaf5;--ink:#252a26;--muted:#6e746d;
--moss:#426b4f;--line:#ddd8ca;--warm:#b65c42}
*{box-sizing:border-box}
html{background:#eceae1}
body{margin:0;color:var(--ink);font-family:"Noto Serif SC","Source Han Serif SC",
"Songti SC","STSong",serif;background:
linear-gradient(90deg,rgba(66,107,79,.035) 1px,transparent 1px),
linear-gradient(rgba(66,107,79,.035) 1px,transparent 1px),#eceae1;
background-size:28px 28px}
.article-shell{width:min(100%,760px);margin:0 auto;padding:42px 22px 64px}
.article-card{position:relative;background:var(--paper);padding:46px 52px 54px;
border:1px solid rgba(64,72,61,.13);box-shadow:0 24px 70px rgba(45,50,42,.12)}
.article-card:before{content:"";position:absolute;left:0;right:0;top:0;height:5px;
background:linear-gradient(90deg,var(--moss),#91a57c 62%,var(--warm))}
.eyebrow{margin:0 0 16px;color:var(--moss);font:700 12px/1.4 ui-sans-serif,
"Microsoft YaHei",sans-serif;letter-spacing:.2em;text-transform:uppercase}
.article-title{margin:0;font-size:clamp(30px,6vw,46px);line-height:1.22;
letter-spacing:-.02em;font-weight:800}
.article-summary{margin:18px 0 0;color:var(--muted);font-size:17px;line-height:1.8}
.article-meta{margin:24px 0 0;padding:14px 0;border-top:1px solid var(--line);
border-bottom:1px solid var(--line);color:var(--muted);
font:13px/1.5 ui-sans-serif,"Microsoft YaHei",sans-serif}
.cover{margin:28px 0 10px}
.cover img{width:100%;height:auto;display:block;border-radius:6px}
.article-body{font-size:17px;overflow-wrap:anywhere}
.article-body figure{margin:1.7em 0}
.article-body figcaption{color:var(--muted);font-size:13px;line-height:1.6;
text-align:center;margin-top:8px}
.disclosure{margin:38px 0 0;padding:16px 18px;border:1px solid var(--line);
border-radius:8px;color:var(--muted);font-size:13px;line-height:1.7;
background:#f5f2e9}
@media(max-width:640px){.article-shell{padding:0}.article-card{padding:34px 22px 42px;
border-left:0;border-right:0}.article-title{font-size:31px}.article-body{font-size:16.5px}}
"""


class ArticleRenderer:
    renderer_version = RENDERER_VERSION

    def render(self, request: RenderRequest) -> str:
        raw_html = markdown.markdown(
            request.markdown_body,
            extensions=["tables", "fenced_code", "sane_lists"],
            output_format="html",
        )
        sanitized = bleach.clean(
            raw_html,
            tags=_ALLOWED_TAGS,
            attributes=_ALLOWED_ATTRIBUTES,
            protocols={"asset", "http", "https", "mailto"},
            strip=True,
        )
        soup = BeautifulSoup(sanitized, "html.parser")
        asset_by_id = {str(asset.stored_file_id): asset for asset in request.inline_assets}
        used_asset_ids: set[str] = set()
        for image in list(soup.find_all("img")):
            source = image.get("src", "")
            if source.startswith("asset:"):
                asset_id = source.removeprefix("asset:")
                asset = asset_by_id.get(asset_id)
                if asset is None:
                    image.replace_with("［图片不可用］")
                    continue
                image["src"] = asset.url
                if asset.alt:
                    image["alt"] = asset.alt
                if asset.caption:
                    figure = soup.new_tag("figure")
                    image.replace_with(figure)
                    figure.append(image)
                    caption = soup.new_tag("figcaption")
                    caption.string = asset.caption
                    figure.append(caption)
                used_asset_ids.add(asset_id)
            elif source in {asset.url for asset in request.inline_assets}:
                used_asset_ids.add(
                    next(
                        str(asset.stored_file_id)
                        for asset in request.inline_assets
                        if asset.url == source
                    )
                )
            else:
                image.decompose()

        for asset in request.inline_assets:
            if str(asset.stored_file_id) in used_asset_ids:
                continue
            soup.append(self._figure(soup, asset))

        for tag in soup.find_all(True):
            style = _STYLE_BY_TAG.get(tag.name)
            if style:
                tag["style"] = style

        cover_html = ""
        if request.cover is not None:
            cover_html = (
                '<figure class="cover">'
                f'<img src="{html.escape(request.cover.url, quote=True)}" '
                f'alt="{html.escape(request.cover.alt, quote=True)}">'
                "</figure>"
            )
        disclosure_html = ""
        if request.disclosure.strip():
            disclosure_html = f'<aside class="disclosure">{html.escape(request.disclosure)}</aside>'
        return (
            "<!doctype html>"
            '<html lang="zh-CN">'
            "<head>"
            '<meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{html.escape(request.title)}</title>"
            f"<style>{_DOCUMENT_CSS}</style>"
            "</head>"
            "<body>"
            '<main class="article-shell">'
            '<article class="article-card">'
            '<p class="eyebrow">宠物行为研究所 · 文章预览</p>'
            f'<h1 class="article-title">{html.escape(request.title)}</h1>'
            f'<p class="article-summary">{html.escape(request.summary)}</p>'
            '<p class="article-meta">科学养宠 · 行为观察 · 理性解读</p>'
            f"{cover_html}"
            f'<section class="article-body">{soup}</section>'
            f"{disclosure_html}"
            "</article>"
            "</main>"
            "</body>"
            "</html>"
        )

    @staticmethod
    def _figure(soup: BeautifulSoup, asset: RenderAsset) -> Tag:
        figure = soup.new_tag("figure")
        image = soup.new_tag("img", src=asset.url, alt=asset.alt)
        figure.append(image)
        if asset.caption:
            caption = soup.new_tag("figcaption")
            caption.string = asset.caption
            figure.append(caption)
        return figure
