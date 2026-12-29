"""Publication decisions from document requests and resolved source snapshots."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.pycode import ModuleAnalyzer
from sphinx.util.tags import Tags


def test_plan_selects_a_visible_owner() -> None:
    alias = viewcode._Request(
        'api', 'alias', 'api.alias', target_conditions=('public',)
    )
    direct = viewcode._Request('impl', 'f', 'impl.f')
    binding = viewcode._Resolved('impl', 'f')
    state = viewcode._State(
        requests={'other': {direct}, 'api': {alias}},
        bindings={direct.source_key: binding, alias.source_key: binding},
        sources={
            'impl': viewcode._Snapshot(
                'def f(): pass', {'f': ('def', 1, 1)}, None, None
            )
        },
    )
    hidden = viewcode._build_publication_plan(state, Tags())
    visible = viewcode._build_publication_plan(state, Tags(['public']))
    assert (
        visible.links
        == hidden.links
        == {
            ('other', direct): ('_modules/impl', 'f'),
            ('api', alias): ('_modules/impl', 'f'),
        }
    )
    assert hidden.pages['impl'].backlinks == {'f': ('other', 'impl.f')}
    assert visible.pages['impl'].backlinks == {'f': ('api', 'api.alias')}


def test_plan_distinguishes_unused_and_whole_module_requests() -> None:
    missing = viewcode._Request('demo', 'missing', None)
    whole = viewcode._Request(
        'demo', None, None, explicit=True, conditions=('include',)
    )
    state = viewcode._State(
        requests={'api': {missing, whole}},
        bindings={
            missing.source_key: viewcode._Resolved('demo', 'missing'),
            whole.source_key: viewcode._Resolved('demo', None),
        },
        sources={'demo': viewcode._Snapshot('text', {}, None, None)},
    )
    hidden = viewcode._build_publication_plan(state, Tags())
    assert not hidden.pages
    assert not hidden.links
    visible = viewcode._build_publication_plan(state, Tags(['include']))
    assert visible.links == {('api', whole): ('_modules/demo', '')}
    assert not visible.pages['demo'].tags
    assert not visible.pages['demo'].backlinks


def test_plan_reserves_existing_source_fragments() -> None:
    code = 'def f(): pass\ndef f(): pass\n'
    definitions = ModuleAnalyzer.for_string(code, 'impl')._get_definition_index()
    first = viewcode._Request('api', 'first', None)
    last = viewcode._Request('api', 'last', 'last')
    state = viewcode._State(
        requests={'api': {first, last}},
        bindings={
            first.source_key: viewcode._Resolved('impl', 'f', first_line=1),
            last.source_key: viewcode._Resolved('impl', 'f', first_line=2),
        },
        sources={
            'impl': viewcode._Snapshot(
                code,
                {'f': ('def', 2, 2), 'f-L1': ('other', 1, 1)},
                None,
                None,
                definitions,
            )
        },
    )
    plan = viewcode._build_publication_plan(state, Tags())
    assert plan.links['api', first] == ('_modules/impl', 'f-L1-2')
    assert plan.links['api', last] == ('_modules/impl', 'f')
    assert plan.pages['impl'].backlinks == {'f': ('api', 'last')}
    assert list(plan.pages['impl'].tags) == ['f-L1-2', 'f']


def test_viewcode_definition_kind() -> None:
    code = 'class Example: pass\ndef Example(): pass\n'
    analyzer = ModuleAnalyzer.for_string(code, 'example')
    snapshot = viewcode._Snapshot(
        code, {'Example': ('def', 2, 2)}, None, None, analyzer._get_definition_index()
    )
    # A static request keeps find_tags() semantics. Only a runtime class
    # identifies the earlier definition, even without a source line.
    static = viewcode._Resolved('example', 'Example')
    runtime = viewcode._Resolved('example', 'Example', kind='class')
    assert viewcode._select_definition(static, snapshot) == ('Example', ('def', 2, 2))
    assert viewcode._select_definition(runtime, snapshot) == (
        'Example',
        ('class', 1, 1),
    )
    provider = replace(snapshot, definitions=None)
    assert viewcode._select_definition(runtime, provider) == ('Example', ('def', 2, 2))


@pytest.mark.parametrize(
    ('tags', 'expected'),
    [
        (
            {'second': ('def', 4, 5), 'first': ('def', 1, 2)},
            [('first', ('def', 1, 2)), ('second', ('def', 4, 5))],
        ),
        (
            {'outer': ('class', 1, 6), 'inner': ('def', 2, 3)},
            [('outer', ('class', 1, 6)), ('inner', ('def', 2, 3))],
        ),
        (
            {'second': ('def', 1, 6), 'first': ('def', 1, 6)},
            [('first', ('def', 1, 6)), ('second', ('def', 1, 6))],
        ),
        (
            {'outer': ('class', 1, 99), 'inner': ('def', 2, 100)},
            [('outer', ('class', 1, 6)), ('inner', ('def', 2, 6))],
        ),
        (
            {'inner': ('def', 1, 3), 'outer': ('class', 1, 6)},
            [('outer', ('class', 1, 6)), ('inner', ('def', 1, 3))],
        ),
    ],
)
def test_viewcode_selected_ranges(
    tags: dict[str, viewcode.SourceTag],
    expected: list[tuple[str, viewcode.SourceTag]],
) -> None:
    before = tags.copy()
    ranges = viewcode._validated_ranges('virtual', 'line\n' * 6, tags)
    assert tags == before
    assert list(ranges.items()) == expected


@pytest.mark.parametrize(
    'tags',
    [
        {'first': ('def', 1, 4), 'second': ('def', 3, 6)},
        {'first': ('def', 7, 8)},
        {'first': ('def', 0, 0)},
        {'first': ('def', 0, 1)},
        {'first': ('def', 2, 1)},
    ],
)
def test_viewcode_invalid_selected_ranges(tags: dict[str, viewcode.SourceTag]) -> None:
    with pytest.raises(ExtensionError, match=r'Invalid viewcode source.*virtual'):
        viewcode._validated_ranges('virtual', 'line\n' * 6, tags)
