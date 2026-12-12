"""`.epro2` / `.eprj3` 工程读取与日志重放。

格式事实（来源，均于 2026-12-12 核对）：

* https://github.com/easyeda/easyeda-eprj3-format —— `.eprj3` 文件夹结构与示例
* https://github.com/easyeda/easyeda-pro-format-skill 的 `FORMATLOG_zh-cn.md` —— V3→V4 变更与判优细节
* lceda-pro 安装目录自带的 `docs/easyeda-format.md` —— 官方对几种工程格式的界定
* 本机 15 份真实工程（942 个文档）实测

要点：

* 记录是行式文本：`外层JSON + "||" + 内层JSON + "|" + LF`。外层 `{type, id, ticket}`。
* 存储是**只追加日志**：同一 `id` 会出现多行，增/删/改都是再写一行。
* 判优规则是 LWW：判优键是「文档 + 归一化 id」，**`type` 不参与比较**；`ticket` 大者胜，
  平票时比该文档 DOCHEAD 的 `client`，**字典序大者胜**。
  这条方向要注意：V3 规范写的是「client 小者保留」，**V4 文档已修正方向**，
  FORMATLOG 明写「老 2.0 文档『小者保留』的写法与实现相反，不可照抄」。
  本机 942 个文档里平票 0 例，所以这一条**只能靠官方文档立住，没有实测支撑**。
* 墓碑：删原子 = 内层置空；删文档 = `{"type":"DELETE_DOC"}` + `{"isDelete":true}`，
  且**载荷必须是 `isDelete` 对象**——发空串会被判成「未删除」，文档反而复活。
* 四种工程格式（`docs/easyeda-format.md`）：`.epro2` 是 ZIP 归档；`.eprj2` 是 SQLite；
  `.eprj` 是 V2 的 SQLite；`.eprj3` 是 **`.epro2` 的解包形态**，一个目录、每个文档一份
  纯文本。记录格式四者同构，所以读取器只差「怎么把文本拿出来」。

这个模块只做「读 + 重放」，不做检查判断。
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path

__all__ = [
    "Document",
    "Project",
    "Record",
    "array_id",
    "open_project",
    "read_eprj3",
    "read_epro2",
    "parse_records",
    "split_documents",
]

_TOMBSTONE = object()

# `.eprj3` 里每个文档一份源码文件，后缀按文档域分。
_EPRJ3_SUFFIXES = (".esch2", ".epcb2", ".epan2")


@dataclass(frozen=True)
class Record:
    type: str
    id: str
    ticket: int
    inner: object
    # 所属 DOCHEAD 的 client。平票判优要用它，所以记在记录上而不是文档上：
    # 同一文档可能被不同终端写过，两个 DOCHEAD 的 client 不一样。
    client: str = ""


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


def _wins(ticket: int, client: str, prev_ticket: int, prev_client: str) -> bool:
    """新记录是否压过旧记录（最终一致性判优）。

    `ticket` 大者胜；平票时所属 DOCHEAD 的 `client` **字典序大者胜**。
    平票且同 client 时后写者胜——日志是只追加的，同一终端连写两条以最后一条为准。
    """
    if ticket != prev_ticket:
        return ticket > prev_ticket
    return client >= prev_client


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
        整文档被 `DELETE_DOC` 删掉时返回空表——删掉的文档不该再贡献任何图元。
        """
        if self._replayed is not None:
            return self._replayed

        best: dict[str, tuple[int, str, str, object]] = {}
        delete_best: tuple[int, str, bool] | None = None

        for rec in self.records:
            if rec.type == "DOCHEAD":
                continue
            if rec.type == "DELETE_DOC":
                # 文档级删除：载荷必须是 `isDelete` 对象，空串会被判成「未删除」。
                deleted = bool(isinstance(rec.inner, dict) and rec.inner.get("isDelete"))
                if delete_best is None or _wins(
                    rec.ticket, rec.client, delete_best[0], delete_best[1]
                ):
                    delete_best = (rec.ticket, rec.client, deleted)
                continue

            alive = rec.inner is not None and rec.inner != ""
            key = rec.id
            prev = best.get(key)
            if prev is None or _wins(rec.ticket, rec.client, prev[0], prev[1]):
                best[key] = (
                    rec.ticket,
                    rec.client,
                    rec.type,
                    rec.inner if alive else _TOMBSTONE,
                )

        if delete_best is not None and delete_best[2]:
            self._replayed = {}
            return self._replayed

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
    """按 DOCHEAD 切分文档；同一 (docType, uuid) 的重复文档合并成一份。

    合并是官方判优规则能成立的前提：同一文档被两个终端写过时，日志里会出现
    两个 DOCHEAD，各自的记录要放在一起按 ticket / client 判优。本机 15 份真实
    工程（942 个文档）里重复 0 例，所以这条同样是**按规范实现、无实测支撑**。

    合并后 `Document.client` 只保留第一个 DOCHEAD 的值（仅用于显示），
    判优用的是每条记录自己带的 `client`。
    """
    docs: list[Document] = []
    by_key: dict[tuple[str, str], Document] = {}
    cur: Document | None = None
    cur_client = ""
    for rec in records:
        if rec.type == "DOCHEAD":
            head = rec.inner if isinstance(rec.inner, dict) else {}
            doc_type = str(head.get("docType") or "")
            uuid = str(head.get("uuid") or "")
            cur_client = str(head.get("client") or "")
            # uuid 为空时不能合并，否则一批匿名文档会被并成一份
            merged = by_key.get((doc_type, uuid)) if uuid else None
            if merged is not None:
                cur = merged
            else:
                cur = Document(
                    doc_type=doc_type,
                    uuid=uuid,
                    version=str(head.get("version") or ""),
                    client=cur_client,
                )
                by_key[(doc_type, uuid)] = cur
                docs.append(cur)
        elif cur is not None:
            cur.records.append(replace(rec, client=cur_client))
    return docs


def _read_zip_member(zf: zipfile.ZipFile, suffix: str) -> bytes | None:
    for name in zf.namelist():
        if name.endswith(suffix) and not name.endswith("/"):
            return zf.read(name)
    return None


def read_epro2(path: Path | str) -> Project:
    """读 `.epro2`（ZIP 归档）。"""
    path = Path(path)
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


def read_eprj3(path: Path | str) -> Project:
    """读 `.eprj3` 文件夹工程。

    结构（来源：https://github.com/easyeda/easyeda-eprj3-format ，2026-12-12 核对）：

        <工程名>/
        ├── <工程名>.eprj3              工程索引（JSON：元数据 + profile 文档树）
        ├── sch/<原理图名>/<图页>.esch2  原理图图页源码
        │                    <原理图名>.ecfg / .evar
        ├── pcb/<PCB 名>.epcb2           PCB 源码
        └── panel/<面板名>.epan2         面板源码

    与 `.epro2` 的唯一区别是「文本从哪来」：那边是 ZIP 里的单个 `.epru`，
    这边是一堆散落的纯文本文件，所以只要把所有源码文件的记录按顺序拼起来。
    """
    path = Path(path)
    if not path.is_dir():
        raise ValueError(f"{path}: 不是文件夹")

    title = path.stem or path.name
    index = next(iter(sorted(path.glob("*.eprj3"))), None)
    if index is not None and index.is_file():
        try:
            meta = json.loads(index.read_text(encoding="utf-8-sig"))
            title = str(meta.get("name") or title)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            pass  # 索引坏了只影响工程名，不该连图一起读不出来

    sources = sorted(
        p
        for p in path.rglob("*")
        if p.is_file() and p.suffix.lower() in _EPRJ3_SUFFIXES
    )
    if not sources:
        raise ValueError(f"{path.name}: 文件夹里没有 .esch2 / .epcb2 / .epan2 源码文件")

    records: list[Record] = []
    for src in sources:
        try:
            records.extend(parse_records(src.read_text(encoding="utf-8-sig")))
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"{src.name}: 读不出来（{exc}）") from exc

    return Project(
        title=title,
        editor_version="",  # `.eprj3` 索引里没有编辑器版本字段
        documents=split_documents(records),
    )


def open_project(path: Path | str) -> Project:
    """按形态自动选读取器：目录走 `.eprj3`，ZIP 走 `.epro2`。"""
    path = Path(path)
    if path.is_dir():
        return read_eprj3(path)
    if path.is_file() and zipfile.is_zipfile(path):
        return read_epro2(path)
    if path.suffix.lower() == ".eprj3":
        raise ValueError(f"{path.name}: 这是 .eprj3 索引文件，需要连同它所在的工程文件夹一起给")
    raise ValueError(f"{path}: 既不是 .eprj3 工程文件夹，也不是 .epro2 归档")
