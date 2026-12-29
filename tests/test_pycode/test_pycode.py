"""Test pycode."""

from __future__ import annotations

import ast
import pickle
import sys
from importlib.machinery import ModuleSpec, SourceFileLoader
from pathlib import Path

import pytest

import sphinx
from sphinx import pycode
from sphinx.errors import PycodeError
from sphinx.pycode import ModuleAnalyzer, _source_definitions
from sphinx.pycode.parser import Parser

SPHINX_MODULE_PATH = Path(sphinx.__file__).resolve().with_suffix('.py')


def test_ModuleAnalyzer_get_module_source() -> None:
    assert isinstance(sphinx.__spec__, ModuleSpec)  # type checking
    assert isinstance(sphinx.__spec__.loader, SourceFileLoader)  # type checking
    assert ModuleAnalyzer.get_module_source('sphinx') == (
        Path(sphinx.__file__),
        sphinx.__spec__.loader.get_source('sphinx'),
    )

    # failed to obtain source information from builtin modules
    with pytest.raises(PycodeError):
        ModuleAnalyzer.get_module_source('builtins')
    with pytest.raises(PycodeError):
        ModuleAnalyzer.get_module_source('itertools')


def test_ModuleAnalyzer_for_string() -> None:
    analyzer = ModuleAnalyzer.for_string('print("Hello world")', 'module_name')
    assert analyzer.modname == 'module_name'
    assert analyzer.srcname == '<string>'


def test_ModuleAnalyzer_for_file() -> None:
    analyzer = ModuleAnalyzer.for_file(SPHINX_MODULE_PATH, 'sphinx')
    assert analyzer.modname == 'sphinx'
    assert analyzer.srcname == str(SPHINX_MODULE_PATH)


def test_ModuleAnalyzer_for_module(rootdir: Path) -> None:
    analyzer = ModuleAnalyzer.for_module('sphinx')
    assert analyzer.modname == 'sphinx'
    assert analyzer.srcname == str(SPHINX_MODULE_PATH)

    saved_path = sys.path.copy()
    sys.path.insert(0, str(rootdir / 'test-pycode'))
    try:
        analyzer = ModuleAnalyzer.for_module('cp_1251_coded')
        docs = analyzer.find_attr_docs()
        assert docs == {('', 'X'): ['It MUST look like X="\u0425"', '']}
    finally:
        sys.path[:] = saved_path


def test_ModuleAnalyzer_find_tags() -> None:
    code = (
        'class Foo(object):\n'  # line: 1
        '    """class Foo!"""\n'
        '    def __init__(self):\n'
        '       pass\n'
        '\n'
        '    def bar(self, arg1, arg2=True, *args, **kwargs):\n'
        '       """method Foo.bar"""\n'
        '       pass\n'
        '\n'
        '    class Baz(object):\n'
        '       def __init__(self):\n'  # line: 11
        '           pass\n'
        '\n'
        'def qux():\n'
        '   """function baz"""\n'
        '   pass\n'
        '\n'
        '@decorator1\n'
        '@decorator2\n'
        'def quux():\n'
        '   pass\n'  # line: 21
        '\n'
        'class Corge(object):\n'
        '    @decorator1\n'
        '    @decorator2\n'
        '    def grault(self):\n'
        '        pass\n'
    )
    analyzer = ModuleAnalyzer.for_string(code, 'module')
    tags = analyzer.find_tags()
    assert set(tags.keys()) == {
        'Foo',
        'Foo.__init__',
        'Foo.bar',
        'Foo.Baz',
        'Foo.Baz.__init__',
        'qux',
        'quux',
        'Corge',
        'Corge.grault',
    }
    assert tags['Foo'] == ('class', 1, 12)  # type, start, end
    assert tags['Foo.__init__'] == ('def', 3, 4)
    assert tags['Foo.bar'] == ('def', 6, 8)
    assert tags['Foo.Baz'] == ('class', 10, 12)
    assert tags['Foo.Baz.__init__'] == ('def', 11, 12)
    assert tags['qux'] == ('def', 14, 16)
    assert tags['quux'] == ('def', 18, 21)
    assert tags['Corge'] == ('class', 23, 27)
    assert tags['Corge.grault'] == ('def', 24, 27)


def test_ModuleAnalyzer_find_attr_docs() -> None:
    code = (
        'class Foo(object):\n'
        '    """class Foo!"""\n'
        '    #: comment before attr1\n'
        '    attr1 = None\n'
        '    attr2 = None  # attribute comment for attr2 (without colon)\n'
        '    attr3 = None  #: attribute comment for attr3\n'
        '    attr4 = None  #: long attribute comment\n'
        '                  #: for attr4\n'
        '    #: comment before attr5\n'
        '    attr5 = None  #: attribute comment for attr5\n'
        '    attr6, attr7 = 1, 2  #: this comment is ignored\n'
        '\n'
        '    def __init__(self):\n'
        '       self.attr8 = None  #: first attribute comment (ignored)\n'
        '       self.attr8 = None  #: attribute comment for attr8\n'
        '       #: comment before attr9\n'
        '       self.attr9 = None  #: comment after attr9\n'
        '       "string after attr9"\n'
        '\n'
        '    def bar(self, arg1, arg2=True, *args, **kwargs):\n'
        '       """method Foo.bar"""\n'
        '       pass\n'
        '\n'
        'def baz():\n'
        '   """function baz"""\n'
        '   pass\n'
        '\n'
        'class Qux: attr1 = 1; attr2 = 2'
    )
    analyzer = ModuleAnalyzer.for_string(code, 'module')
    docs = analyzer.find_attr_docs()
    assert set(docs) == {
        ('Foo', 'attr1'),
        ('Foo', 'attr3'),
        ('Foo', 'attr4'),
        ('Foo', 'attr5'),
        ('Foo', 'attr6'),
        ('Foo', 'attr7'),
        ('Foo', 'attr8'),
        ('Foo', 'attr9'),
    }
    assert docs['Foo', 'attr1'] == ['comment before attr1', '']
    assert docs['Foo', 'attr3'] == ['attribute comment for attr3', '']
    assert docs['Foo', 'attr4'] == ['long attribute comment', '']
    assert docs['Foo', 'attr4'] == ['long attribute comment', '']
    assert docs['Foo', 'attr5'] == ['attribute comment for attr5', '']
    assert docs['Foo', 'attr6'] == ['this comment is ignored', '']
    assert docs['Foo', 'attr7'] == ['this comment is ignored', '']
    assert docs['Foo', 'attr8'] == ['attribute comment for attr8', '']
    assert docs['Foo', 'attr9'] == ['string after attr9', '']
    assert analyzer.tagorder == {
        'Foo': 0,
        'Foo.__init__': 8,
        'Foo.attr1': 1,
        'Foo.attr2': 2,
        'Foo.attr3': 3,
        'Foo.attr4': 4,
        'Foo.attr5': 5,
        'Foo.attr6': 6,
        'Foo.attr7': 7,
        'Foo.attr8': 10,
        'Foo.attr9': 12,
        'Foo.bar': 13,
        'baz': 14,
        'Qux': 15,
        'Qux.attr1': 16,
        'Qux.attr2': 17,
    }


@pytest.mark.parametrize(
    ('opening', 'closing'), [('(', ')'), ('[', '][0]'), ('{', '}')]
)
@pytest.mark.parametrize(
    ('definition', 'name', 'kind'),
    [
        ('def second():\n    return 42', 'second', 'def'),
        ('async def second():\n    return 42', 'second', 'def'),
        ('class Second:\n    pass', 'Second', 'class'),
    ],
)
@pytest.mark.parametrize('decorated', [False, True])
def test_definition_ranges_after_matrix_operator(
    opening: str,
    closing: str,
    definition: str,
    name: str,
    kind: str,
    decorated: bool,
) -> None:
    decorators = (
        '@(\n    lambda function: function\n)\n# comment\n\n@decorator\n'
        if decorated
        else ''
    )
    code = (
        f'def first(a, b):\n    return {opening}\n        a\n        @ b\n    {closing}\n\n'
        f'{decorators}{definition}\n'
    )
    analyzer = ModuleAnalyzer.for_string(code, 'matrix_example')
    assert analyzer.find_tags() == {
        'first': ('def', 1, 5),
        name: (kind, 7, 14 if decorated else 8),
    }


def test_definition_ranges_after_explicit_matrix_continuation() -> None:
    code = 'def first(a, b):\n    return a \\\n        @ b\n\ndef second():\n    return 42\n'
    analyzer = ModuleAnalyzer.for_string(code, 'matrix_example')
    assert analyzer.find_tags() == {
        'first': ('def', 1, 3),
        'second': ('def', 5, 6),
    }


def test_ModuleAnalyzer_find_attr_docs_for_posonlyargs_method() -> None:
    code = (
        'class Foo(object):\n'
        '    def __init__(self, /):\n'
        '       self.attr = None  #: attribute comment\n'
    )
    analyzer = ModuleAnalyzer.for_string(code, 'module')
    docs = analyzer.find_attr_docs()
    assert set(docs) == {('Foo', 'attr')}
    assert docs['Foo', 'attr'] == ['attribute comment', '']
    assert analyzer.tagorder == {'Foo': 0, 'Foo.__init__': 1, 'Foo.attr': 2}


def test_definition_occurrences_and_accessors() -> None:
    code = """class Example:
    @property
    def value(self):
        return 1

    @value.setter
    def value(self, value):
        pass

    @value.deleter
    def value(self):
        pass
"""
    analyzer = ModuleAnalyzer.for_string(code, 'example')
    assert analyzer.find_tags()['Example.value'] == ('def', 10, 12)
    assert analyzer._get_definition_index().find('Example.value') == ('def', 10, 12)
    assert analyzer._get_definition_index().find('Example.value', first_line=3) == (
        'def',
        2,
        4,
    )
    assert analyzer._get_definition_index().find(
        'Example.value', accessor='getter'
    ) == ('def', 2, 4)
    assert analyzer._get_definition_index().find(
        'Example.value', accessor='setter'
    ) == ('def', 6, 8)
    assert analyzer._get_definition_index().find(
        'Example.value', accessor='deleter'
    ) == (
        'def',
        10,
        12,
    )
    assert analyzer._get_definition_index().find('Example.value', first_line=99) is None
    assert analyzer._get_definition_index().find(
        'Example.value', first_line=10, accessor='getter'
    ) == (
        'def',
        2,
        4,
    )
    assert analyzer._get_definition_index().find('missing') is None


@pytest.mark.parametrize(
    ('role', 'decorator'),
    [('getter', 'property'), ('setter', 'value.setter'), ('deleter', 'value.deleter')],
)
def test_repeated_accessor(role: str, decorator: str) -> None:
    analyzer = ModuleAnalyzer.for_string(
        'class Example:\n'
        f'    @{decorator}\n'
        '    def value(self): pass\n'
        f'    @value.{role}\n'
        '    def value(self): pass\n',
        'example',
    )
    index = pickle.loads(pickle.dumps(analyzer._get_definition_index()))
    assert index.find('Example.value', accessor=role) is None
    assert index.find('Example.value', first_line=99, accessor=role) is None
    assert index.find('Example.value', first_line=2, accessor=role) == ('def', 2, 3)
    assert index.find('Example.value', first_line=5, accessor=role) == ('def', 4, 5)
    assert analyzer.find_tags()['Example.value'] == ('def', 4, 5)


def test_accessor_in_repeated_class() -> None:
    analyzer = ModuleAnalyzer.for_string(
        'class Example:\n'
        '    @property\n'
        '    def value(self): return 1\n'
        'class Example:\n'
        '    @property\n'
        '    def value(self): return 2\n',
        'example',
    )
    assert (
        analyzer._get_definition_index().find('Example.value', accessor='getter')
        is None
    )
    assert analyzer._get_definition_index().find('Example.value', first_line=5) == (
        'def',
        5,
        6,
    )
    assert analyzer._get_definition_index().find('Example') == ('class', 4, 6)


def test_conditional_accessors() -> None:
    analyzer = ModuleAnalyzer.for_string(
        'if enabled:\n'
        '    class Example:\n'
        '        if available:\n'
        '            @property\n'
        '            def value(self): return 1\n'
        '        else:\n'
        '            @property\n'
        '            def value(self): return 2\n'
        '        try:\n'
        '            import optional\n'
        '        except ImportError:\n'
        '            @value.setter\n'
        '            def value(self, new): pass\n',
        'example',
    )
    find = analyzer._get_definition_index().find
    assert find('Example.value', accessor='setter') == ('def', 12, 13)
    assert find('Example.value', accessor='getter') is None
    assert find('Example.value', first_line=7, accessor='getter') == ('def', 7, 8)
    # A stale getter line now points into the setter.
    assert find('Example.value', first_line=12, accessor='getter') is None


def test_undecorated_accessor() -> None:
    analyzer = ModuleAnalyzer.for_string(
        'class Example:\n'
        '    def get_value(self): return 1\n'
        '    value = property(get_value)\n'
        '    @value.setter\n'
        '    def value(self, new): pass\n',
        'example',
    )
    find = analyzer._get_definition_index().find
    assert find('Example.get_value', accessor='getter') is None
    assert find('Example.get_value', first_line=2, accessor='getter') == ('def', 2, 2)
    assert find('Example.value', first_line=4, accessor='getter') is None


def test_definition_index_with_type_alias() -> None:
    analyzer = ModuleAnalyzer.for_string(
        '#: An alias.\ntype Alias = int\n\ndef example(): pass\n', 'example'
    )
    assert analyzer.find_tags() == {'example': ('def', 4, 4)}
    assert analyzer.find_attr_docs() == {('', 'Alias'): ['An alias.', '']}


def test_definition_index_serialization() -> None:
    analyzer = ModuleAnalyzer.for_string(
        'class Example:\n'
        '    @property\n'
        '    def value(self): return 1\n'
        '    @value.setter\n'
        '    def value(self, value): pass\n',
        'example',
    )
    index = pickle.loads(pickle.dumps(analyzer._get_definition_index()))
    assert index.find('Example.value') == ('def', 4, 5)
    assert index.find('Example.value', accessor='getter') == ('def', 2, 3)
    assert index.find('Example.value', first_line=3) == ('def', 2, 3)
    assert index.find('Example.value', first_line=999) is None
    assert index.find('Example.value', first_line=999, accessor='setter') == (
        'def',
        4,
        5,
    )
    index.occurrences.clear()
    assert analyzer._get_definition_index().find(
        'Example.value', accessor='getter'
    ) == ('def', 2, 3)


def test_definition_lookup_reuses_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    analyzer = ModuleAnalyzer.for_string(
        'class Example:\n'
        '    @property\n'
        '    def value(self): return 1\n'
        '    @value.setter\n'
        '    def value(self, value): pass\n',
        'example',
    )
    analyzer.find_tags()

    def unexpected_parse(*args: object, **kwargs: object) -> None:
        pytest.fail('definition lookup reparsed analyzed source')

    with monkeypatch.context() as patch:
        patch.setattr(ast, 'parse', unexpected_parse)
        assert analyzer._get_definition_index().find(
            'Example.value', accessor='getter'
        ) == (
            'def',
            2,
            3,
        )
        assert analyzer._get_definition_index().find(
            'Example.value', accessor='setter'
        ) == (
            'def',
            4,
            5,
        )


@pytest.mark.parametrize('by_file', [False, True])
def test_source_definitions_reuse_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by_file: bool
) -> None:
    code = 'class Example:\n    @property\n    def value(self): return 1\n'
    monkeypatch.setattr(ModuleAnalyzer, 'cache', {})
    if by_file:
        filename = tmp_path / 'example.py'
        filename.write_text(code, encoding='utf-8')
        analyzer = ModuleAnalyzer.for_file(filename, 'example')
    else:
        filename = None
        analyzer = ModuleAnalyzer.for_string(code, 'example')
        ModuleAnalyzer.cache['module', 'example'] = analyzer
    analyzer.find_tags().clear()
    before = ModuleAnalyzer.cache.copy()

    def unexpected_parse(_parser: Parser) -> None:
        pytest.fail('reparsed an existing definition index')

    monkeypatch.setattr(Parser, 'parse', unexpected_parse)
    index = _source_definitions('example', code, filename)
    assert index.find('Example.value', accessor='getter') == ('def', 2, 3)
    index.occurrences.clear()
    index.accessors.clear()
    assert analyzer._get_definition_index().find(
        'Example.value', accessor='getter'
    ) == ('def', 2, 3)
    assert ModuleAnalyzer.cache == before


def test_source_definitions_stale_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    code = 'def original(): pass\n'
    analyzer = ModuleAnalyzer.for_string(code, 'example')
    previous = analyzer._get_definition_index()
    monkeypatch.setattr(ModuleAnalyzer, 'cache', {('module', 'example'): analyzer})
    changed = _source_definitions('example', 'def changed(): pass\n', None)
    assert changed.find('changed') == ('def', 1, 1)
    assert analyzer.code == code

    version = (999, 'test', (3, 13))
    monkeypatch.setattr(pycode, '_DEFINITION_INDEX_VERSION', version)
    refreshed = _source_definitions('example', code, None, previous=previous)
    assert refreshed.version == version
    assert refreshed.occurrences == previous.occurrences
    assert analyzer._get_definition_index() == previous


def test_definition_physical_lines() -> None:
    code = 'a = "foo\u2028bar"\n# before\fafter\ndef f(): pass\n'
    code += 'x = 42  #: Documented.\n'
    analyzer = ModuleAnalyzer.for_string(code, 'example')
    assert analyzer.find_tags()['f'] == ('def', 3, 3)
    assert analyzer.find_attr_docs()['', 'x'] == ['Documented.', '']


def test_repeated_parse_replaces_accessors() -> None:
    parser = Parser('class C:\n    @property\n    def x(self): pass\n')
    for _ in range(2):
        parser.parse()
        assert parser.accessors == {'C.x': [(3, 'getter')]}
