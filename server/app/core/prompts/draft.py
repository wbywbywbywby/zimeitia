"""
写稿和改稿共用的输出约定。调用方在改稿时额外传入父稿与修改意见。
"""

WRITE_DRAFT = "写完整中文长文，返回 title、body、claims；每个 claim 含 id、text（逐字引用正文的完整主张）、risk(general/medical)"
