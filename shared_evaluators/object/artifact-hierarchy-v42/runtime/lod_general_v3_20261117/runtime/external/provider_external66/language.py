"""Translate human-readable text without changing executable structure or assets.

English translations are authored and reviewed in the interactive session.
Preparation applies a complete local translation memory and never calls a model.
"""
from __future__ import annotations

import ast
import collections
import hashlib
import io
import json
import re
import tokenize
from pathlib import Path

from .common import now, read, write

HAN = re.compile('[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]')
NUMBERS = re.compile(r'[-+]?\d+(?:\.\d+)*(?:[eE][-+]?\d+)?')
NON_ASCII = re.compile(r'[^\x00-\x7f]+')
CODE_SPANS = re.compile(r'`([^`]+)`')


def text_file(path):
    try:
        text = Path(path).read_text(encoding='utf-8')
        return text if '\0' not in text else None
    except (UnicodeError, OSError):
        return None


def unit_id(text):
    return hashlib.sha256(text.encode()).hexdigest()


def json_values(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if HAN.search(key):
                raise ValueError('Non-English JSON protocol key requires explicit migration')
            yield from json_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from json_values(item)
    elif isinstance(value, str) and HAN.search(value):
        yield value


def python_parts(text):
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if not HAN.search(token.string):
            continue
        if token.type == tokenize.COMMENT:
            yield token, token.string.lstrip('# ')
        elif token.type == tokenize.STRING:
            value = ast.literal_eval(token.string)
            if not isinstance(value, str):
                raise ValueError('Unexpected non-text localized Python literal')
            yield token, value
        elif token.type == getattr(tokenize, 'FSTRING_MIDDLE', -1):
            yield token, token.string
        else:
            raise ValueError('Localized executable identifier or f-string needs explicit migration')


def units(path, text):
    if path.suffix == '.json':
        yield from json_values(json.loads(text))
    elif path.suffix == '.py':
        for token, value in python_parts(text):
            if token.type == getattr(tokenize, 'FSTRING_MIDDLE', -1):
                yield from (m.group() for m in NON_ASCII.finditer(value) if HAN.search(m.group()))
            else:
                yield value
    elif path.suffix == '.md':
        # Paragraph boundaries preserve Markdown structure and keep requests small.
        for paragraph in re.split(r'(\n\s*\n)', text):
            if HAN.search(paragraph):
                yield paragraph
    else:
        # HTML/TOML markup and ASCII protocol strings remain byte-for-byte intact.
        for match in NON_ASCII.finditer(text):
            if HAN.search(match.group()):
                yield match.group()


def validate_translation(source, target):
    if (not isinstance(target, str) or HAN.search(target) or
            (not target.strip() and source != '\u4e2a')):
        raise ValueError('Translation is empty or still contains Chinese')
    if collections.Counter(NUMBERS.findall(source)) != collections.Counter(NUMBERS.findall(target)):
        raise ValueError('Translation changed numeric literals')
    # Chinese prose inside backticks is translatable, including formula labels.
    # Every originally ASCII-only technical span must still occur verbatim.
    protected = collections.Counter(s for s in CODE_SPANS.findall(source) if not HAN.search(s))
    if protected - collections.Counter(CODE_SPANS.findall(target)):
        raise ValueError('Translation changed backtick-delimited technical identifiers')


def translate_object(value, translations):
    if isinstance(value, dict):
        return {key: translate_object(item, translations) for key, item in value.items()}
    if isinstance(value, list):
        return [translate_object(item, translations) for item in value]
    if isinstance(value, str) and HAN.search(value):
        return translations[unit_id(value)]
    return value


def localized_literal(value, translations):
    if unit_id(value) in translations:
        return translations[unit_id(value)]
    # Formatted-string constants are translated in their literal spans only;
    # interpolated expressions and format specifications stay untouched.
    return NON_ASCII.sub(lambda m: translations[unit_id(m.group())]
                         if HAN.search(m.group()) else m.group(), value)


def python_fingerprint(text):
    parsed = ast.parse(text)
    for node in ast.walk(parsed):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and HAN.search(node.value):
            node.value = '<localized-text>'
    return ast.dump(parsed, include_attributes=False)


def apply(path, text, translations):
    if path.suffix == '.json':
        result = json.dumps(translate_object(json.loads(text), translations), ensure_ascii=False, indent=2) + '\n'
    elif path.suffix == '.py':
        lines = text.splitlines(keepends=True)
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        replacements = []
        for token, value in python_parts(text):
            start = offsets[token.start[0] - 1] + token.start[1]
            end = offsets[token.end[0] - 1] + token.end[1]
            if token.type == getattr(tokenize, 'FSTRING_MIDDLE', -1):
                def fragment(match):
                    if not HAN.search(match.group()):
                        return match.group()
                    value = translations[unit_id(match.group())]
                    return (value.replace('\\', '\\\\').replace("'", "\\'").replace('"', '\\"')
                            .replace('{', '{{').replace('}', '}}'))
                replacement = NON_ASCII.sub(fragment, text[start:end])
            else:
                replacement = translations[unit_id(value)]
            if token.type == tokenize.COMMENT:
                replacement = '# ' + replacement.replace('\n', '\n# ')
            elif token.type == tokenize.STRING:
                replacement = repr(replacement)
            replacements.append((start, end, replacement))
        result = text
        for start, end, replacement in reversed(replacements):
            result = result[:start] + replacement + result[end:]
        # Compare the actual translated AST against a literal-only rewrite.
        expected = ast.parse(text)
        for node in ast.walk(expected):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and HAN.search(node.value):
                node.value = localized_literal(node.value, translations)
        if ast.dump(expected, include_attributes=False) != ast.dump(ast.parse(result), include_attributes=False):
            raise ValueError('Translation changed Python execution structure: ' + str(path))
    elif path.suffix == '.md':
        result = ''.join(translations[unit_id(part)] if HAN.search(part) else part
                         for part in re.split(r'(\n\s*\n)', text))
    else:
        result = NON_ASCII.sub(lambda m: translations[unit_id(m.group())]
                               if HAN.search(m.group()) else m.group(), text)
    if HAN.search(result):
        raise ValueError('Untranslated Chinese text remains: ' + str(path))
    if path.suffix == '.json':
        json.loads(result)
    return result


def request_batch(*args, **kwargs):
    raise RuntimeError('Translation API calls are disabled; finish the local reviewed memory interactively')


def translate_tree(root, targets, credential):
    needed, files = {}, []
    for directory in targets:
        for path in sorted(directory.rglob('*')):
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            if HAN.search(str(path.relative_to(directory))):
                raise ValueError('Chinese filename requires explicit migration: ' + str(path))
            text = text_file(path)
            if text is None:
                continue
            # JSON may contain escaped Chinese even when its raw bytes are ASCII.
            contents = list(units(path, text)) if HAN.search(text) or path.suffix == '.json' else []
            if contents:
                files.append((path, text))
                for value in contents:
                    needed[unit_id(value)] = value
    memory_path = root / 'preparation/TRANSLATION_MEMORY.json'
    translations = read(memory_path, {})
    for identifier, translated in translations.items():
        if identifier in needed:
            validate_translation(needed[identifier], translated)
    pending = [(identifier, value) for identifier, value in needed.items() if identifier not in translations]
    if pending:
        write(root / 'preparation/MISSING_TRANSLATIONS.json',
              [{'id': identifier, 'source': value} for identifier, value in pending])
        raise ValueError('Local translation memory is incomplete; no network translation or file changes performed')
    write(root / 'PREPARATION_STATUS.json', {'phase': 'applying_reviewed_local_translations',
          'updated_at': now(), 'unique_units': len(needed), 'remaining_units': 0,
          'translation_calls': 0, 'solver_requests_sent': 0})
    for path, original in files:
        path.write_text(apply(path, original, translations))
    return {'translated_files': len(files), 'unique_translation_units': len(needed), 'translation_calls': 0, 'translation_mode': 'interactive_reviewed_local_memory'}
