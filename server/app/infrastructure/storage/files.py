"""
本地文件读写。

业务代码保存相对路径，FileStorage 负责限定根目录和计算文件内容的 SHA-256 校验值。
"""

import hashlib
from pathlib import Path


class FileStorage:
    def __init__(self, root: Path) -> None:
        """
        解析绝对存储路径，必要时创建目录。

        Args:
            root: 本地文件存储的根目录。
        """
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def resolve(self, relative_path: str) -> Path:
        """
        将相对路径解析为实际路径，阻止访问存储根目录之外的目标。

        Args:
            relative_path: 相对于存储根目录的文件路径。

        Returns:
            经过边界检查的绝对路径。
        """
        path = (self.root / relative_path).resolve()
        if self.root not in path.parents and path != self.root:
            raise ValueError("Storage path escapes configured root")
        return path

    def write_bytes(self, relative_path: str, data: bytes) -> str:
        """
        创建上级目录并写入二进制内容。

        Args:
            relative_path: 相对于存储根目录的文件路径。
            data: 准备写入的文件字节。

        Returns:
            文件内容的 SHA-256 十六进制摘要。
        """
        path = self.resolve(relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def write_text(self, relative_path: str, text: str) -> str:
        """
        以 UTF-8 编码保存文本。

        Args:
            relative_path: 相对于存储根目录的文件路径。
            text: 待处理的文本。

        Returns:
            实际写入的字节对应的 SHA-256 摘要。
        """
        return self.write_bytes(relative_path, text.encode("utf-8"))

    def read_bytes(self, relative_path: str) -> bytes:
        """
        读取已有文件。

        Args:
            relative_path: 相对于存储根目录的文件路径。

        Returns:
            原始文件字节。
        """
        return self.resolve(relative_path).read_bytes()
