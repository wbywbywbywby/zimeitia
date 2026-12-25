import hashlib
from pathlib import Path


class FileStorage:
    def __init__(self, root: Path) -> None:
        """执行“__init__”这一步业务逻辑。"""
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def resolve(self, relative_path: str) -> Path:
        """把相对文件路径限制在配置的存储目录内。"""
        path = (self.root / relative_path).resolve()
        if self.root not in path.parents and path != self.root:
            raise ValueError("Storage path escapes configured root")
        return path

    def write_bytes(self, relative_path: str, data: bytes) -> str:
        """保存二进制文件并返回内容校验值。"""
        path = self.resolve(relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def write_text(self, relative_path: str, text: str) -> str:
        """按 UTF-8 编码保存文本文件。"""
        return self.write_bytes(relative_path, text.encode("utf-8"))

    def read_bytes(self, relative_path: str) -> bytes:
        """读取存储目录中的文件内容。"""
        return self.resolve(relative_path).read_bytes()

"""把生成的文件安全地写入本地存储，并计算校验值。"""

