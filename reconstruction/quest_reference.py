"""Read display references from the generated OngoingQuestInfoList Lua format."""
from dataclasses import dataclass
from pathlib import Path
import re
import json


_ENTRY = re.compile(r'^\t\[(\d{1,10})\]\s*=\s*\{', re.M)
_STRING = r'"((?:[^"\\\r\n]|\\.)*)"'
_TITLE = re.compile(r'^\t\tTitle\s*=\s*' + _STRING, re.M)
_DESCRIPTION = re.compile(r'^\t\tDescription\s*=\s*\{(.*?)^\t\t\}', re.M | re.S)
_TEXT = re.compile(r'^\t\t\t' + _STRING, re.M)
_NAV = re.compile(r'<NAVI>\[([^\r\n]*?)\]<INFO>([A-Za-z0-9_@.-]+),(\d{1,5}),(\d{1,5})(?:,[-\d,]+)?</INFO></NAVI>')
_ITEM = re.compile(r'<ITEM>\[[^\r\n]*?\]<INFO>(\d{1,10})</INFO></ITEM>')
_ESCAPE = re.compile(r'\\(["\\nrt])')
_ESCAPES = {'n': '\n', 'r': '\r', 't': '\t', '"': '"', '\\': '\\'}
# Auriga 8d3d850e, src/map/script.c run_func() questinfo condition gate.
_CONDITION_ARITY = {'checkquest': (1, 1), 'countitem': (1, 1),
                    'getvariableofnpc': (2, 2), 'getelementofarray': (2, 129)}
_CONDITION_TOKEN = re.compile(_STRING + r'|([A-Za-z_][A-Za-z0-9_]*)\s*\(|([()[\]{},;"]|//|/\*)')


@dataclass(frozen=True)
class QuestReference:
    title: str
    description: tuple[str, ...]
    navigation: tuple[tuple[str, str, int, int], ...]
    item_ids: tuple[int, ...]


def check_questinfo_condition(condition):
    """Check delimiters and supported Auriga function signatures."""
    delimiters = []
    for token in _CONDITION_TOKEN.finditer(condition):
        name, mark = token[2], token[3]
        if name:
            if name.lower() not in _CONDITION_ARITY:
                raise ValueError(f'参照版の questinfo 条件では {name}() を使用できません')
            delimiters.append(('(', name, [token.end() - 1]))
        elif mark in ('(', '['):
            delimiters.append((mark, None, []))
        elif mark == ',':
            if delimiters and delimiters[-1][1]:
                delimiters[-1][2].append(token.start())
        elif mark in (')', ']'):
            if not delimiters or delimiters[-1][0] != {')': '(', ']': '['}[mark]:
                raise ValueError('条件式の括弧が対応していません')
            _, function, boundaries = delimiters.pop()
            if function:
                boundaries.append(token.start())
                arguments = [condition[left + 1:right].strip() for left, right in zip(boundaries, boundaries[1:])]
                minimum, maximum = _CONDITION_ARITY[function.lower()]
                if not minimum <= len(arguments) <= maximum or not all(arguments):
                    expected = str(minimum) if minimum == maximum else f'{minimum}～{maximum}'
                    raise ValueError(f'{function}() に必要な引数は {expected} 個です（空欄不可）')
        elif mark == '"':
            raise ValueError('条件式の文字列が閉じていません')
        elif mark:
            raise ValueError('条件式に文区切り・ブロック・コメントは使えません')
    if delimiters:
        raise ValueError('条件式の括弧が閉じていません')


def questinfo_draft(icon, color, condition):
    """Format one explicitly entered rule for placement in OnInit."""
    icon, color, condition = (field.strip() for field in (icon, color, condition))
    if not re.fullmatch(r'(?:QTYPE_[A-Z0-9_]+|[0-9]{1,5})', icon):
        raise ValueError('アイコンに QTYPE_ 定数または数値を入力してください')
    if color and not re.fullmatch(r'(?:QMARK_[A-Z0-9_]+|[0-9]{1,5})', color):
        raise ValueError('色に QMARK_ 定数または数値を入力してください')
    if any(not char.isprintable() for char in condition):
        raise ValueError('条件式に制御文字は使えません')
    check_questinfo_condition(condition)
    args = [icon]
    if color or condition:
        args.append(color or 'QMARK_NONE')
    if condition:
        args.append(json.dumps(condition, ensure_ascii=False))
    return 'questinfo ' + ', '.join(args) + ';'


def questinfo_rules_draft(rules):
    """Render registration statements in first-match order for an existing OnInit."""
    statements = []
    shadowed = []
    unconditional = False
    for number, (icon, color, condition) in enumerate(rules, 1):
        try:
            statements.append(questinfo_draft(icon, color, condition))
        except ValueError as exc:
            raise ValueError(f'ルール {number} — {exc}') from exc
        if unconditional:
            shadowed.append(number)
        unconditional |= not condition.strip()
    return '\n'.join(statements), shadowed


def questinfo_draft_document(rules):
    rows = [list(row) for row in rules]
    if len(rows) > 128 or any(
        len(row) != 3 or any(type(value) is not str or len(value) > 1024 for value in row)
        for row in rows
    ):
        raise ValueError('下書きは最大128ルール、1項目1024文字までです')
    return dict(kind='kyrie_questinfo_draft', version=1, rules=rows)


def load_questinfo_draft(path):
    limit = 4 * 1024 * 1024
    with Path(path).open('rb') as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('下書きファイルが 4 MiB を超えています')
    document = json.loads(raw.decode('utf-8-sig'))
    if (type(document) is not dict or document.get('kind') != 'kyrie_questinfo_draft'
            or type(document.get('version')) is not int or document['version'] != 1
            or type(document.get('rules')) is not list
            or any(type(row) is not list for row in document['rules'])):
        raise ValueError('対応する questinfo 下書き形式ではありません')
    return tuple(tuple(row) for row in questinfo_draft_document(document['rules'])['rules'])


def quest_status_conditions(quest_id):
    """Explicit checks for the Auriga 8d3d850e checkquest bit flags."""
    if type(quest_id) is not int or not 0 < quest_id < 2 ** 31:
        return ()
    call = f'checkquest({quest_id})'
    return (
        ('クエストなし', f'{call} == 0'),
        ('受注中', f'({call} & 0x01) != 0'),
        ('討伐カウンタ条件を満たす', f'({call} & 0x04) != 0'),
        ('クエスト完了済み', f'({call} & 0x08) != 0'),
    )


QUESTINFO_COMPARISON_OPERATORS = ('>=', '>', '==', '!=', '<=', '<')
_INTEGER_VARIABLE = re.compile(r"(?:\$@?|##?|@|\.|')?[A-Za-z_][A-Za-z0-9_]*")


def questinfo_comparison(variable, operator, value, npc_name=''):
    """Build a numeric comparison from fields explicitly supplied by the editor."""
    variable, npc_name = variable.strip(), npc_name.strip()
    if not _INTEGER_VARIABLE.fullmatch(variable):
        raise ValueError('数値変数名を入力してください（例: BaseLevel、QUEST_PROGRESS）')
    if operator not in QUESTINFO_COMPARISON_OPERATORS or type(value) is not int or not -(2 ** 31) <= value < 2 ** 31:
        raise ValueError('比較演算子または整数値が無効です')
    if variable.startswith("'"):
        if not npc_name or not npc_name.isprintable():
            raise ValueError("NPC 固有の '変数を参照するには NPC 名を入力してください")
        variable = f'getvariableofnpc({variable}, {json.dumps(npc_name, ensure_ascii=False)})'
    elif npc_name:
        raise ValueError("NPC 名は NPC 固有の '変数にだけ指定できます")
    return f'{variable} {operator} {value}'


def load_quest_references(path):
    with Path(path).open('rb') as source:
        raw = source.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError('クエスト資料が 8 MiB を超えています')
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp932')
    if not re.search(r'^QuestInfoList\s*=\s*\{', text, re.M):
        raise ValueError('QuestInfoList テーブルが見つかりません')

    def unescape(value):
        return _ESCAPE.sub(lambda match: _ESCAPES[match[1]], value)

    entries = list(_ENTRY.finditer(text))
    references = {}
    for index, entry in enumerate(entries):
        end = entries[index + 1].start() if index + 1 < len(entries) else len(text)
        block = text[entry.end():end]
        title = _TITLE.search(block)
        if not title:
            continue
        quest_id = int(entry[1])
        if not 0 < quest_id <= 0xffffffff or quest_id in references:
            raise ValueError('クエスト資料の ID が重複または範囲外です')
        section = _DESCRIPTION.search(block)
        description = tuple(unescape(line) for line in _TEXT.findall(section[1])) if section else ()
        prose = '\n'.join(description)
        navigation = tuple(dict.fromkeys((name, map_name, int(x), int(y))
                                         for name, map_name, x, y in _NAV.findall(prose)))
        items = tuple(dict.fromkeys(int(item) for item in _ITEM.findall(prose)))
        references[quest_id] = QuestReference(unescape(title[1]), description, navigation, items)
    if not references:
        raise ValueError('対応する形式のクエスト項目が見つかりません')
    return references
