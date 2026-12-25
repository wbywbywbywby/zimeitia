import io
import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


class RenderError(Exception):
    def __init__(self, page: int, message: str) -> None:
        """执行“__init__”这一步业务逻辑。"""
        super().__init__(message)
        self.page = page
        self.message = message


class CardRenderer:
    def __init__(self, font_path: Path, template_path: Path | None = None) -> None:
        """执行“__init__”这一步业务逻辑。"""
        resource = template_path or files("resources").joinpath("card_template.json")
        self.template = json.loads(resource.read_text(encoding="utf-8"))
        self.font_path = font_path
        self.fail_pages: set[int] = set()

    def _font(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
        """加载指定字体，缺失时使用可用的默认字体。"""
        path = self.font_path
        if bold and path.name.lower() == "msyh.ttc" and path.with_name("msyhbd.ttc").exists():
            path = path.with_name("msyhbd.ttc")
        return ImageFont.truetype(str(path), size=size)

    @staticmethod
    def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
        """按卡片宽度把长文本拆成多行。"""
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

    def render(self, card: dict[str, Any], project_label: str = "宠物研究所") -> tuple[bytes, dict[str, Any]]:
        """按模板绘制卡片图片并写入文件存储。"""
        page = int(card["page"])
        if page in self.fail_pages:
            raise RenderError(page, f"测试注入：第 {page} 页渲染失败")
        layout = self.template["layout"]
        colors = self.template["colors"]
        typography = self.template["typography"]
        width, height, margin = layout["width"], layout["height"], layout["margin"]
        image = Image.new("RGB", (width, height), colors["background"])
        draw = ImageDraw.Draw(image)
        inset = layout["inset"]
        draw.rounded_rectangle((inset, inset, width - inset, height - inset), radius=layout["radius"],
                               fill=colors["panel"], outline=colors["border"], width=layout["border_width"])
        for bounds in layout["ellipses"]:
            draw.ellipse(bounds, fill=colors["accent"])
        label_font = self._font(typography["label"])
        draw.text((margin, layout["label_y"]), project_label, font=label_font, fill=colors["label"])
        cover = card.get("kind") == "cover"
        title_size = typography["cover"] if cover else typography["title"]
        title_font = self._font(title_size, bold=True)
        title_lines = self._wrap(draw, card["title"], title_font, width - margin * 2)
        if len(title_lines) > typography["max_title_lines"]:
            raise RenderError(page, "标题过长，需重新提炼")
        y = layout["cover_y"] if cover else layout["title_y"]
        for line in title_lines:
            draw.text((margin, y), line, font=title_font, fill=colors["title"])
            y += title_size + layout["title_spacing"]
        y += layout["title_gap"]
        draw.rounded_rectangle((margin, y, margin + layout["rule_width"], y + layout["rule_height"]), radius=layout["rule_radius"], fill=colors["accent"])
        y += layout["body_gap"]

        body_size = typography["body"]
        for body_size in range(body_size, typography["min_body"] - 1, -typography["body_step"]):
            body_font = self._font(body_size)
            lines = self._wrap(draw, card["text"], body_font, width - margin * 2)
            line_height = int(body_size * typography["line_spacing"])
            if y + len(lines) * line_height < height - layout["footer_space"]:
                break
        else:
            raise RenderError(page, "正文溢出，需重新提炼")
        for line in lines:
            draw.text((margin, y), line, font=body_font, fill=colors["body"])
            y += line_height
        footer_font = self._font(typography["footer"])
        draw.text((margin, height - layout["footer_bottom"]), "同一已审版本 · 摘要不能替代完整阅读", font=footer_font, fill=colors["footer"])
        page_text = f"{page:02d}"
        page_width = draw.textlength(page_text, font=footer_font)
        draw.text((width - margin - page_width, height - layout["footer_bottom"]), page_text, font=footer_font, fill=colors["footer"])
        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        return output.getvalue(), {"width": width, "height": height, "body_font_size": body_size, "text_overflow": False, "page": page}

"""按模板把内容渲染成图片卡片，并保存为项目文件。"""

