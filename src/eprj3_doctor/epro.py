"""`.epro2` / `.eprj3` 工程读取与日志重放。

格式事实（来源：https://prodocs.lceda.cn/cn/format/ 与
https://github.com/easyeda/easyeda-eprj3-format ，2026-12-12 核对）：

* 记录是行式��本：`外层JSON + "||" + 内层JSON + "|" + LF`。外层 `{type, id, ticket}`。
* 存储是**只追加日志**：同一 `id` 会出现多行，增/删/改都是再写一行。
* 判优规则是 LWW：按「文档 + 归一化 id」分组，`ticket` 大者胜；
  平票时比该文档 DOCHEAD 的 `client`，**字典序大者胜**（官方注明老文档写反了）。
* 墓碑：删原子 = 内层置空；删文档 = `{"type":"DELETE_DOC"}` + `{"isDelete":true}`。
* `.epro2` 是 ZIP，内含 `project2.json` + `<工程名>.epru`（整工程文档流）；
  `.eprj3` 是文件夹，索引文件 + 每文档一文件。两者记录格式同构。

这个模块只做「读 + 重放」，不做检查判断。
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "Document",
    "Project",
    "Record",
    "array_id",
    "read_epro2",
    "parse_records",
    "split_documents",
]

_TOMBSTONE = object()


@dataclass(frozen=True)
class Record:
    type: str
    id: str
    ticket: int
    inner: object


def _normalize_id(raw: object) -> str:
    """统一 id 表示。

    有的 id 是裸 uuid 字符串，有的是 JSON 数组文本（如 '["NET","GND"]'）。
    数组文本要规范化后再当键，否则同一对象会因为空格/顺序不同被当成两个。

    2026-12-12 实测：磁盘上写的是**转义后的 JSON 字符串**
    （`"id":"[\"POURED\",\"1bce831a66002fb0\"]"`），所以走字符串分支。
    数组形态这里也认，免得别的写入方给出的是纯数组时前后对不上。
    """
    if raw is None:
        return ""
    if isinstance(raw, (list, tuple)):
        return json.dumps(list(raw), ensure_ascii=False, separators=(",", ":"))
    if isinstance(raw, str) and raw[:1] == "[":
        try:
            return json.dumps(json.loads(raw), ensure_ascii=False, separators=(",", ":"))
        except json.JSONDecodeError:
            return raw
    return str(raw)


def array_id(key: str) -> list[str]:
    """把数组型 id 拆成字段表。

    `'["POURED","05280d8f9f02b92e"]'` -> `["POURED", "05280d8f9f02b92e"]`；
    不是数组就返回空表。调用方要自己判断长度，因为各种 id 的字段数不一样。
    """
    try:
        value = json.loads(key)
    except (json.JSONDecodeError, TypeError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def parse_records(text: str) -> list[Record]:
    """把整篇文档流切成记录。

    单行坏掉不抛异常：编辑器写盘时可能正在写最后一行，丢掉它比整篇失败合理。
    返回原始顺序（重放需要顺序）。
    """
    out: list[Record] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        head, sep, tail = line.partition("||")
        if not sep:
            continue
        try:
            outer = json.loads(head)
        except json.JSONDecodeError:
            continue
        payload = tail.rstrip("|")
        inner: object = None
        if payload.strip():
            try:
                inner = json.loads(payload)
            except json.JSONDecodeError:
                continue
        out.append(
            Record(
                type=str(outer.get("type") or ""),
                id=_normalize_id(outer.get("id")),
                ticket=int(outer.get("ticket") or 0),
                inner=inner,
            )
        )
    return out


@dataclass
class Document:
    doc_type: str
    uuid: str
    version: str = ""
    client: str = ""
    records: list[Record] = field(default_factory=list)
    _replayed: dict[str, tuple[str, object]] | None = field(default=None, repr=False)

    def replay(self) -> dict[str, tuple[str, object]]:
        """LWW 重放。

        返回 归一化id -> (外层类型, 生效内层) 的活对象表；墓碑已剔除。
        """
        if self._replayed is not None:
            return self._replayed

        best: dict[str, tuple[int, str, str, object]] = {}
        for rec in self.records:
            if rec.type == "DOCHEAD":
                continue
            if (
                rec.type == "DELETE_DOC"
                and isinstance(rec.inner, dict)
                and rec.inner.get("isDelete")
            ):
                key = rec.id or "__doc__"
                best[key] = (rec.ticket, self.client, rec.type, _TOMBSTONE)
                continue
            alive = rec.inner is not None and rec.inner != ""
            key = rec.id
            prev = best.get(key)
            # ticket 大者胜；平票比 DOCHEAD 的 client，字典序大者胜
            if prev is None or (rec.ticket, self.client) >= (prev[0], prev[1]):
                best[key] = (
                    rec.ticket,
                    self.client,
                    rec.type,
                    rec.inner if alive else _TOMBSTONE,
                )

        self._replayed = {
            k: (v[2], v[3]) for k, v in best.items() if v[3] is not _TOMBSTONE
        }
        return self._replayed

    def of_type(self, *types: str) -> list[tuple[str, dict]]:
        """取指定外层类型的活记录，返回 (归一化id, 内层对象)。"""
        wanted = set(types)
        return [
            (key, inner)
            for key, (typ, inner) in self.replay().items()
            if typ in wanted and isinstance(inner, dict)
        ]


@dataclass
class Project:
    title: str
    editor_version: str
    documents: list[Document]

    def by_type(self, *doc_types: str) -> list[Document]:
        wanted = set(doc_types)
        return [d for d in self.documents if d.doc_type in wanted]

    @property
    def pcb(self) -> Document | None:
        docs = self.by_type("PCB")
        return docs[0] if docs else None


def split_documents(records: list[Record]) -> list[Document]:
    docs: list[Document] = []
    cur: Document | None = None
    for rec in records:
        if rec.type == "DOCHEAD":
            head = rec.inner if isinstance(rec.inner, dict) else {}
            cur = Document(
                doc_type=str(head.get("docType") or ""),
                uuid=str(head.get("uuid") or ""),
                version=str(head.get("version") or ""),
                client=str(head.get("client") or ""),
            )
            docs.append(cur)
        elif cur is not None:
            cur.records.append(rec)
    return docs


def _read_zip_member(zf: zipfile.ZipFile, suffix: str) -> bytes | None:
    for name in zf.namelist():
        if name.endswith(suffix) and not name.endswith("/"):
            return zf.read(name)
    return None


def read_epro2(path: Path) -> Project:
    """读 `.epro2`（ZIP 归档）。"""
    with zipfile.ZipFile(path) as zf:
        proj_raw = _read_zip_member(zf, "project2.json") or _read_zip_member(zf, "project.json")
        title, editor = "", ""
        if proj_raw:
            try:
                meta = json.loads(proj_raw.decode("utf-8-sig"))
                title = str(meta.get("title") or "")
                editor = str(meta.get("editorVersion") or "")
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
        epru = _read_zip_member(zf, ".epru")
        if epru is None:
            raise ValueError(f"{path.name}: 归档里没有 .epru 文档流")
        text = epru.decode("utf-8-sig")
    return Project(
        title=title,
        editor_version=editor,
        documents=split_documents(parse_records(text)),
    )
