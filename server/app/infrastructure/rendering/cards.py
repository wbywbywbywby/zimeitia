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

from PIL import Image, ImageDraw, ImageFont


class RenderError(Exception):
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
    def __init__(self, font_path: Path, template_path: Path | None = None) -> None:
        """
        读取卡片模板并保存字体路径。

        Args:
            font_path: 中文字体文件路径。
            template_path: 自定义模板路径，省略时读取内置模板。
        """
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

    def render(self, card: dict[str, Any], project_label: str = "宠物研究所") -> tuple[bytes, dict[str, Any]]:
        """
        绘制一张封面或正文卡片。

        先确定标题占用的空间，再尝试缩小正文，给页脚保留位置。
        标题超出行数限制或正文缩到下限仍放不下时抛出 RenderError。

        Args:
            card: 单张卡片的数据，包括页码、标题和正文。
            project_label: 显示在卡片顶部的品牌文字。

        Returns:
            PNG 字节和页码、画布尺寸、实际正文字号等元数据。
        """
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

        # 每次缩小一个模板指定的步长，直到正文可以放进剩余空间。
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
