"""Highlight code blocks using Pygments."""

from __future__ import annotations

import inspect
import json
import sys
from functools import partial
from hashlib import sha256
from importlib import import_module
from typing import TYPE_CHECKING

import pygments
from pygments import highlight
from pygments.filters import ErrorToken
from pygments.formatters import HtmlFormatter, LatexFormatter
from pygments.lexers import (
    CLexer,
    PythonConsoleLexer,
    PythonLexer,
    RstLexer,
    TextLexer,
    get_lexer_by_name,
    guess_lexer,
)
from pygments.style import StyleMeta
from pygments.styles import get_style_by_name
from pygments.util import ClassNotFound

import sphinx
from sphinx.locale import __
from sphinx.pygments_styles import NoneStyle, SphinxStyle
from sphinx.util import logging, texescape

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Any

    from pygments.formatter import Formatter
    from pygments.lexer import Lexer
    from pygments.style import Style

logger = logging.getLogger(__name__)

lexers: dict[str, Lexer] = {}
lexer_classes: dict[str, type[Lexer] | partial[Lexer]] = {
    'none': partial(TextLexer, stripnl=False),
    'python': partial(PythonLexer, stripnl=False),
    'pycon': partial(PythonConsoleLexer, stripnl=False),
    'rest': partial(RstLexer, stripnl=False),
    'c': partial(CLexer, stripnl=False),
}


def _lexer_name(source: str, lang: str) -> str:
    if lang in {'py', 'python', 'py3', 'python3', 'default'}:
        return 'pycon' if source.startswith('>>>') else 'python'
    return 'pycon' if lang == 'pycon3' else lang


escape_hl_chars = {
    ord('\\'): '\\PYGZbs{}',
    ord('{'): '\\PYGZob{}',
    ord('}'): '\\PYGZcb{}',
}

# used if Pygments is available
# MEMO: no use of \protected here to avoid having to do hyperref extras,
# (if in future code highlighting in sectioning titles is activated):
# the definitions here use only robust, protected or chardef tokens,
# which are all known to the hyperref re-encoding for bookmarks.
# The " is troublesome because we would like to use \text\textquotedbl
# but \textquotedbl is *defined to raise an error* (!) if the font
# encoding is OT1.  This however could happen from 'fontenc' key.
# MEMO: the Pygments escapes with \char`\<char> syntax, if the document
# uses old OT1 font encoding, work correctly only in monospace font.
# MEMO: the Pygmentize output mark-up is always with a {} after.
_LATEX_ADD_STYLES = r"""
% Sphinx redefinitions
% Originally to obtain a straight single quote via package textcomp, then
% to fix problems for the 5.0.0 inline code highlighting (captions!).
% The \text is from amstext, a dependency of sphinx.sty.  It is here only
% to avoid build errors if for some reason expansion is in math mode.
\def\PYGZbs{\text\textbackslash}
\def\PYGZus{\_}
\def\PYGZob{\{}
\def\PYGZcb{\}}
\def\PYGZca{\text\textasciicircum}
\def\PYGZam{\&}
\def\PYGZlt{\text\textless}
\def\PYGZgt{\text\textgreater}
\def\PYGZsh{\#}
\def\PYGZpc{\%}
\def\PYGZdl{\$}
\def\PYGZhy{\sphinxhyphen}% defined in sphinxlatexstyletext.sty
\def\PYGZsq{\text\textquotesingle}
\def\PYGZdq{"}
\def\PYGZti{\text\textasciitilde}
\makeatletter
% use \protected to allow syntax highlighting in captions
\protected\def\PYG#1#2{\PYG@reset\PYG@toks#1+\relax+{\PYG@do{#2}}}
\makeatother
"""


class PygmentsBridge:
    # Set these attributes if you want to have different Pygments formatters
    # than the default ones.
    html_formatter = HtmlFormatter[str]
    latex_formatter = LatexFormatter[str]

    def __init__(
        self,
        dest: str = 'html',
        stylename: str = 'sphinx',
        latex_engine: str | None = None,
    ) -> None:
        self.dest = dest
        self.latex_engine = latex_engine

        style = self.get_style(stylename)
        self.formatter_args: dict[str, Any] = {'style': style}
        if dest == 'html':
            self.formatter: type[Formatter[str]] = self.html_formatter
        else:
            self.formatter = self.latex_formatter
            self.formatter_args['commandprefix'] = 'PYG'

    def get_style(self, stylename: str) -> type[Style]:
        if not stylename or stylename == 'sphinx':
            return SphinxStyle
        elif stylename == 'none':
            return NoneStyle
        elif '.' in stylename:
            module, stylename = stylename.rsplit('.', 1)
            return getattr(import_module(module), stylename)
        else:
            return get_style_by_name(stylename)

    def get_formatter(self, **kwargs: Any) -> Formatter[str]:
        kwargs.update(self.formatter_args)
        return self.formatter(**kwargs)

    def get_lexer(
        self,
        source: str,
        lang: str,
        opts: dict[str, Any] | None = None,
        force: bool = False,
        location: Any = None,
    ) -> Lexer:
        if not opts:
            opts = {}

        lang = _lexer_name(source, lang)

        if lang in lexers:
            # just return custom lexers here (without installing raiseonerror filter)
            return lexers[lang]
        elif lang in lexer_classes:
            lexer = lexer_classes[lang](**opts)
        else:
            try:
                if lang == 'guess':
                    lexer = guess_lexer(source, **opts)
                else:
                    lexer = get_lexer_by_name(lang, **opts)
            except ClassNotFound:
                logger.warning(
                    __('Pygments lexer name %r is not known'),
                    lang,
                    location=location,
                    type='misc',
                    subtype='highlighting_failure',
                )
                lexer = lexer_classes['none'](**opts)

        if not force:
            lexer.add_filter('raiseonerror')

        return lexer

    def highlight_block(
        self,
        source: str,
        lang: str,
        opts: dict[str, Any] | None = None,
        force: bool = False,
        location: Any = None,
        **kwargs: Any,
    ) -> str:
        output, _retried = self._highlight_block(
            source, lang, opts, force, location, **kwargs
        )
        return output

    def _highlight_block(
        self,
        source: str,
        lang: str,
        opts: dict[str, Any] | None = None,
        force: bool = False,
        location: Any = None,
        **kwargs: Any,
    ) -> tuple[str, bool]:
        """Return formatted output and whether lexing required a retry."""
        if not isinstance(source, str):
            source = source.decode()

        lexer = self.get_lexer(source, lang, opts, force, location)

        # highlight via Pygments
        formatter = self.get_formatter(**kwargs)
        retried = False
        try:
            hlsource = highlight(source, lexer, formatter)
        except ErrorToken as err:
            retried = True
            # this is most probably not the selected language,
            # so let it pass un highlighted
            if lang == 'default':
                lang = 'none'  # automatic highlighting failed.
            else:
                logger.warning(
                    __(
                        'Lexing literal_block %r as "%s" resulted in an error at token: %r. '
                        'Retrying in relaxed mode.'
                    ),
                    source,
                    lang,
                    str(err),
                    type='misc',
                    subtype='highlighting_failure',
                    location=location,
                )
                if force:
                    lang = 'none'
                else:
                    force = True
            lexer = self.get_lexer(source, lang, opts, force, location)
            hlsource = highlight(source, lexer, formatter)

        if self.dest == 'html':
            return hlsource, retried
        else:
            # MEMO: this is done to escape Unicode chars with non-Unicode engines
            return texescape.hlescape(hlsource, self.latex_engine), retried

    def get_stylesheet(self) -> str:
        formatter = self.get_formatter()
        if self.dest == 'html':
            return formatter.get_style_defs('.highlight')
        else:
            return formatter.get_style_defs() + _LATEX_ADD_STYLES


def _highlight_source_html(
    bridge: PygmentsBridge,
    source: str,
    language: str,
    *,
    opts: Mapping[str, Any],
    linenos: bool,
    read: Callable[[str], str | None],
    write: Callable[[str, str], None],
) -> str:
    """Highlight a whole source file, preserving physical line positions.

    For cacheable input, call ``read`` first. Only call ``write`` for that same
    key after a cache miss and successful highlighting without a retry.
    """
    options = dict(opts, stripnl=False, stripall=False)
    numbering = 'inline' if linenos else ''
    identity = _get_highlighting_fingerprint(
        bridge, source, language, linenos=linenos, opts=options
    )
    if identity is None:
        return bridge.highlight_block(source, language, opts=options, linenos=numbering)
    if (cached := read(identity)) is not None:
        return cached
    output, retried = bridge._highlight_block(
        source, language, opts=options, linenos=numbering
    )
    # Even silent default-to-text recovery can invoke a different, custom lexer.
    if not retried:
        write(identity, output)
    return output


# Overrides on either the bridge instance or its class need public dispatch.
_BRIDGE_METHODS = (
    PygmentsBridge.highlight_block,
    PygmentsBridge._highlight_block,
    PygmentsBridge.get_lexer,
    PygmentsBridge.get_formatter,
    PygmentsBridge.get_stylesheet,
)
_FINGERPRINT_VERSION = 2
_SOURCE_LEXERS = {'python': PythonLexer, 'pycon': PythonConsoleLexer, 'none': TextLexer}


def _get_highlighting_fingerprint(
    bridge: PygmentsBridge,
    source: str,
    language: str,
    *,
    linenos: bool,
    opts: dict[str, Any] | None = None,
) -> str | None:
    """Return a cache key for supported HTML highlighting, or None for public dispatch."""
    if (
        type(bridge) is not PygmentsBridge
        or bridge.dest != 'html'
        or bridge.formatter is not HtmlFormatter
        or bridge.formatter_args.keys() != {'style'}
        or any(
            inspect.getattr_static(bridge, method.__name__) is not method
            for method in _BRIDGE_METHODS
        )
    ):
        return None

    # Arbitrary options can install executable filters. Only reuse the known
    # line-preserving source mode, optionally with a fixed tab width.
    tabsize = opts.get('tabsize', 0) if opts else 0
    if opts and (
        opts.keys() - {'stripnl', 'stripall', 'tabsize'}
        or opts.get('stripnl', False) is not False
        or opts.get('stripall', False) is not False
        or type(tabsize) is not int
    ):
        return None

    resolved = _lexer_name(source, language)
    factory = lexer_classes.get(resolved)
    if (
        resolved not in _SOURCE_LEXERS
        or resolved in lexers
        or not isinstance(factory, partial)
        or factory.func is not _SOURCE_LEXERS[resolved]
        or factory.args
        or factory.keywords != {'stripnl': False}
    ):
        return None

    style = bridge.formatter_args['style']
    if (
        type(style) is not StyleMeta
        or inspect.getattr_static(style, 'style_for_token')
        is not StyleMeta.style_for_token
    ):
        return None

    # Recompute the effective style to catch in-process configuration changes.
    formatter = bridge.get_formatter(linenos='inline' if linenos else '')
    stylesheet = formatter.get_style_defs('.highlight')
    return json.dumps(
        (
            _FINGERPRINT_VERSION,
            sphinx.__version__,
            pygments.__version__,
            sys.implementation.name,
            sys.version_info[:2],
            sha256(source.encode(errors='surrogatepass')).hexdigest(),
            language,
            resolved,
            tabsize,
            linenos,
            style.__module__,
            style.__qualname__,
            sha256(stylesheet.encode(errors='surrogatepass')).hexdigest(),
        ),
        separators=(',', ':'),
    )
