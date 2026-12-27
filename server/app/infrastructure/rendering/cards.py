"""
小红书卡片渲染器。

从模板读取配色、尺寸和字号，用 Pillow 测量中文文字并生成 PNG。
文件保存和素材登记由渠道服务完成。
"""

import io
import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.config import Settings
from app.infrastructure.models.image import QwenImage
from app.infrastructure.rendering.prompts import build_image_prompt


class RenderError(Exception):
    TITLE_TOO_LONG = "标题过长，需重新提炼"
    TITLE_OVERLAP = "标题与插画区域重叠"
    BODY_OVERFLOW = "正文溢出，需重新提炼"
    COPY_ERRORS = {TITLE_TOO_LONG, TITLE_OVERLAP, BODY_OVERFLOW}

    def __init__(self, page: int, message: str) -> None:
        """
        记录渲染失败的页码和原因，供渠道服务定位失败页。

        Args:
            page: 发生渲染错误的页码。
            message: 展示给调用方的错误说明。
        """
        super().__init__(message)
        self.page = page
        self.message = message


class CardRenderer:
    def __init__(self, font_path: Path, template_path: Path | None = None, *,
                 generator: QwenImage | None = None, pet_appearances: dict[str, str] | None = None) -> None:
        """
        读取卡片模板并保存字体路径。

        Args:
            font_path: 中文字体文件路径。
            template_path: 自定义模板路径，省略时读取内置模板。
        """
        self.generator = generator
        self.pet_appearances = pet_appearances or {}
        resource = template_path or files("resources").joinpath("card_template.json")
        self.template = json.loads(resource.read_text(encoding="utf-8"))
        self.font_path = font_path
        self.fail_pages: set[int] = set()

    def _font(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
        """
        按指定字号加载字体。微软雅黑有对应粗体文件时可优先选用。

        Args:
            size: 字体像素大小。
            bold: 是否优先使用加粗字体。

        Returns:
            Pillow 可用于测量和绘图的字体实例。
        """
        path = self.font_path
        if bold and path.name.lower() == "msyh.ttc" and path.with_name("msyhbd.ttc").exists():
            path = path.with_name("msyhbd.ttc")
        return ImageFont.truetype(str(path), size=size)

    @staticmethod
    def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
        """
        保留原有段落换行，逐字测量并根据宽度折行。

        Args:
            draw: 用于测量文字宽度的绘图对象。
            text: 待处理的文本。
            font: 用于测量的字体。
            width: 一行文字可使用的最大像素宽度。

        Returns:
            按原文顺序排列的每行文字。
        """
        lines: list[str] = []
        for paragraph in text.splitlines() or [""]:
            current = ""
            for char in paragraph:
                candidate = current + char
                if current and draw.textlength(candidate, font=font) > width:
                    lines.append(current)
                    current = char
                else:
                    current = candidate
            lines.append(current)
        return lines

    @classmethod
    def from_settings(cls, settings: Settings) -> "CardRenderer":
        """密钥留空时使用本地模板。"""
        generator = QwenImage(settings) if settings.active_image_model != "local" else None
        return cls(settings.font_path, settings.card_template_path, generator=generator,
                   pet_appearances=settings.pet_appearances)

    @property
    def image_model(self) -> str:
        return self.generator.model if self.generator else "local"

    async def close(self) -> None:
        """释放图片接口使用的 HTTP 连接池。"""
        if self.generator:
            await self.generator.client.aclose()

    async def render_card(self, card: dict[str, Any], species: str, project_label: str = "宠物研究所", *,
                          character: str = "", medical: bool = False,
                          evidence_hint: str = "", page_count: int | None = None) -> tuple[bytes, dict[str, Any]]:
        """先检查排版，再按画面简报生成配图。排版失败不消耗生图额度。"""
        if not character:
            character = self.pet_appearances.get(species) or (
                "奶油色虎斑猫，戴浅绿色项圈" if "猫" in species else f"{species}，戴浅绿色项圈"
            )
        prompt = build_image_prompt(card, character, medical=medical)
        if not self.generator:
            content, metadata = self.render(card, project_label, evidence_hint=evidence_hint, page_count=page_count)
            metadata["image_prompt"] = prompt
            return content, metadata
        image, metadata, bounds = self._draw_template(card, project_label, True, evidence_hint, page_count)
        illustration = await self.generator.generate(prompt)
        self._paste_art(image, illustration, bounds)
        metadata.update(image_prompt=prompt, image_model=self.generator.model,
                        generation_parameters=dict(self.generator.parameters), ai_generated=True)
        return self._encode(image), metadata

    def render(self, card: dict[str, Any], project_label: str = "宠物研究所", *,
               illustration: Image.Image | None = None, evidence_hint: str = "",
               page_count: int | None = None) -> tuple[bytes, dict[str, Any]]:
        """离线模板也支持调用方提供的本地插画。"""
        image, metadata, bounds = self._draw_template(
            card, project_label, illustration is not None, evidence_hint, page_count
        )
        if illustration is not None:
            self._paste_art(image, illustration, bounds)
        return self._encode(image), metadata

    @staticmethod
    def _encode(image: Image.Image) -> bytes:
        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        return output.getvalue()

    def _paste_art(self, image: Image.Image, illustration: Image.Image, bounds: tuple[int, int, int, int]) -> None:
        """取竖版插画对应的非留白区，避免把整张图再次缩进小框。"""
        left, top, right, bottom = bounds
        source = illustration.convert("RGB")
        if source.width * image.height == source.height * image.width:
            source = source.resize(image.size, Image.Resampling.LANCZOS).crop(bounds)
        else:
            # 兼容其他比例的本地素材，保留完整主体。
            source = ImageOps.pad(source, (right - left, bottom - top), color=self.template["colors"]["background"])
        image.paste(source, (left, top))

    def _draw_template(self, card: dict[str, Any], project_label: str, has_art: bool, evidence_hint: str,
                       page_count: int | None) -> tuple[Image.Image, dict[str, Any], tuple[int, int, int, int]]:
        page = int(card["page"])
        if page in self.fail_pages:
            raise RenderError(page, f"测试注入：第 {page} 页渲染失败")
        layout = self.template["layout"]
        colors = self.template["colors"]
        typography = self.template["typography"]
        width, height, margin = layout["width"], layout["height"], layout["margin"]
        image = Image.new("RGB", (width, height), colors["background"])
        draw = ImageDraw.Draw(image)
        cover = card.get("kind") == "cover"
        end = height - layout["footer_space"]
        art_top = layout.get("cover_art_top", int(height * .35)) if cover else layout.get("inner_art_top", int(height * .42))
        art_left = 0 if cover else layout.get("inner_art_left", int(width * .52))
        bounds = (art_left, art_top, width, end)
        text_width = width - 2 * margin
        label_font = self._font(typography["label"], bold=True)
        label_y = layout["label_y"]
        draw.ellipse((margin, label_y + 9, margin + 22, label_y + 31), fill=colors["accent"])
        label = project_label
        if draw.textlength(label, font=label_font) > text_width - 42:
            label = self._wrap(draw, label, label_font, text_width - 42 - int(label_font.getlength("…")))[0] + "…"
        draw.text((margin + 42, label_y), label, font=label_font, fill=colors["label"])
        draw.line((margin, label_y + 66, width - margin, label_y + 66), fill=colors["border"], width=2)

        title_size = typography["cover"] if cover else typography["title"]
        title_font = self._font(title_size, bold=True)
        title_lines = self._wrap(draw, card["title"], title_font, text_width)
        # 封面优先在问题和清单之间断行，避免把「清单」两个字单独挤到下一行。
        if cover and len(title_lines) == 2:
            title = card["title"]
            for split in range(1, len(title)):
                if title[split - 1] in "？?！!，：":
                    parts = [title[:split], title[split:]]
                    if all(draw.textlength(part, font=title_font) <= text_width for part in parts):
                        title_lines = parts
                        break
        if len(title_lines) > typography["max_title_lines"]:
            raise RenderError(page, RenderError.TITLE_TOO_LONG)
        y = layout["cover_y"] if cover else layout["title_y"]
        if not has_art:
            y += height // 5 if cover else height // 10
        for line in title_lines:
            draw.text((margin, y), line, font=title_font, fill=colors["title"])
            y += title_size + layout["title_spacing"]

        if cover:
            y += 16 if has_art else 64
            body_limit = art_top - 12 if has_art else end - margin
            body_size = min(typography["body"], 36) if has_art else typography["body"]
        else:
            y += layout["title_gap"]
            draw.rounded_rectangle((margin, y, margin + layout["rule_width"], y + layout["rule_height"]),
                                   radius=layout["rule_radius"], fill=colors["accent"])
            y += layout["body_gap"]
            body_limit = end - 28
            body_size = typography["body"] if has_art else typography["body"] + 8
            if has_art:
                text_width = art_left - margin - 30
                if y >= art_top:
                    raise RenderError(page, RenderError.TITLE_OVERLAP)

        # 同一页先按模板字号排版，必要时逐步缩小。保留每项独立换行。
        for body_size in range(body_size, typography["min_body"] - 1, -typography["body_step"]):
            body_font = self._font(body_size)
            paragraphs = [self._wrap(draw, line, body_font, text_width) for line in card["text"].splitlines()]
            line_height = int(body_size * typography["line_spacing"])
            paragraph_gap = 0 if cover else body_size // 2
            body_height = sum(map(len, paragraphs)) * line_height + (len(paragraphs) - 1) * paragraph_gap
            if y + body_height <= body_limit:
                break
        else:
            raise RenderError(page, RenderError.BODY_OVERFLOW)
        if not has_art:
            padding = 28
            draw.rounded_rectangle((margin - padding, y - padding, width - margin + padding,
                                    y + body_height + padding), radius=layout["radius"], fill=colors["panel"])
            draw.rounded_rectangle((margin - padding, y, margin - padding + 7, y + body_height),
                                   radius=4, fill=colors["accent"])
        for paragraph in paragraphs:
            for line in paragraph:
                draw.text((margin, y), line, font=body_font, fill=colors["body"])
                y += line_height
            y += paragraph_gap

        footer_font = self._font(typography["footer"])
        page_text = f"{page:02d} / {page_count:02d}" if page_count else f"{page:02d}"
        page_width = draw.textlength(page_text, font=footer_font)
        footer_y = height - layout["footer_bottom"]
        draw.text((width - margin - page_width, footer_y), page_text, font=footer_font, fill=colors["footer"])
        if evidence_hint:
            hint_lines = self._wrap(draw, evidence_hint, footer_font, width - 2 * margin - int(page_width) - 32)
            if len(hint_lines) > 2:
                raise RenderError(page, "证据提示过长")
            for index, line in enumerate(hint_lines):
                draw.text((margin, footer_y + (index - len(hint_lines) + 1) * 34), line,
                          font=footer_font, fill=colors["footer"])
        metadata = {"width": width, "height": height, "body_font_size": body_size, "text_overflow": False,
                    "page": page, "visual_brief": card.get("visual_brief", {}), "image_prompt": "",
                    "image_model": "local", "generation_parameters": {}, "ai_generated": False}
        return image, metadata, bounds
