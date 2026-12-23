"""Saf PyQt6 kod sözdizimi renklendirici (harici paket bağımlılığı olmadan)."""
import re
from PyQt6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat


def _fmt(color: str, bold: bool = False, italic: bool = False) -> QTextCharFormat:
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Weight.Bold)
    if italic:
        f.setFontItalic(True)
    return f


_LANGUAGE_ALIASES = {
    "py": "python",
    "python3": "python",
    "sh": "bash",
    "zsh": "bash",
    "shell": "bash",
    "console": "bash",
    "js": "javascript",
    "jsx": "javascript",
    "ts": "javascript",
    "tsx": "javascript",
    "typescript": "javascript",
    "c": "cpp",
    "cc": "cpp",
    "cxx": "cpp",
    "h": "cpp",
    "hpp": "cpp",
    "c++": "cpp",
    "rs": "rust",
    "htm": "html",
    "xhtml": "html",
    "xml": "html",
    "svg": "html",
    "yml": "yaml",
}

_KEYWORDS = {
    "python": (
        "False", "None", "True", "and", "as", "assert", "async", "await", "break",
        "class", "continue", "def", "del", "elif", "else", "except", "finally",
        "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal",
        "not", "or", "pass", "raise", "return", "try", "while", "with", "yield",
        "match", "case",
    ),
    "bash": (
        "if", "then", "else", "elif", "fi", "for", "in", "do", "done", "while",
        "until", "case", "esac", "function", "return", "exit", "export", "local",
        "readonly", "set", "unset", "sudo", "cd", "echo", "printf", "grep", "awk",
        "sed", "find", "chmod", "chown", "mkdir", "rm", "cp", "mv", "cat", "curl",
    ),
    "javascript": (
        "async", "await", "break", "case", "catch", "class", "const", "continue",
        "default", "delete", "do", "else", "export", "extends", "false", "finally",
        "for", "from", "function", "if", "import", "in", "instanceof", "interface",
        "let", "new", "null", "of", "return", "static", "super", "switch", "this",
        "throw", "true", "try", "type", "typeof", "undefined", "var", "void", "while",
    ),
    "cpp": (
        "auto", "bool", "break", "case", "catch", "char", "class", "const", "constexpr",
        "continue", "default", "delete", "do", "double", "else", "enum", "explicit",
        "extern", "false", "float", "for", "friend", "if", "inline", "int", "long",
        "namespace", "new", "noexcept", "nullptr", "operator", "override", "private",
        "protected", "public", "return", "short", "signed", "sizeof", "static", "struct",
        "switch", "template", "this", "throw", "true", "try", "typedef", "typename",
        "union", "unsigned", "using", "virtual", "void", "volatile", "while",
    ),
    "rust": (
        "as", "async", "await", "break", "const", "continue", "crate", "dyn", "else",
        "enum", "extern", "false", "fn", "for", "if", "impl", "in", "let", "loop",
        "match", "mod", "move", "mut", "pub", "ref", "return", "self", "Self",
        "static", "struct", "super", "trait", "true", "type", "unsafe", "use",
        "where", "while",
    ),
    "sql": (
        "SELECT", "FROM", "WHERE", "INSERT", "INTO", "VALUES", "UPDATE", "SET",
        "DELETE", "CREATE", "TABLE", "DROP", "ALTER", "JOIN", "LEFT", "RIGHT",
        "INNER", "OUTER", "ON", "GROUP", "BY", "ORDER", "ASC", "DESC", "LIMIT",
        "AS", "AND", "OR", "NOT", "NULL", "IS", "IN", "DISTINCT", "HAVING", "COUNT",
        "SUM", "AVG", "MIN", "MAX", "PRIMARY", "KEY", "INDEX", "UNIQUE",
    ),
}

_BUILTINS = {
    "python": (
        "abs", "all", "any", "bool", "bytes", "dict", "enumerate", "filter", "float",
        "int", "isinstance", "len", "list", "map", "max", "min", "open", "print",
        "range", "repr", "round", "set", "sorted", "str", "sum", "super", "tuple",
        "type", "zip", "self", "cls", "Exception", "ValueError", "TypeError",
    ),
}


class CodeSyntaxHighlighter(QSyntaxHighlighter):
    """Çok dilli, sıfır bağımlılıklı PyQt6 kod renklendirici."""

    def __init__(self, document, language: str = "text"):
        super().__init__(document)
        raw = (language or "text").strip().lower()
        self.language = _LANGUAGE_ALIASES.get(raw, raw)
        self._rules: list[tuple[re.Pattern, QTextCharFormat]] = []
        self._build_rules()

    def _build_rules(self):
        kw_fmt = _fmt("#c084fc", bold=True)       # mor (anahtar kelimeler)
        builtin_fmt = _fmt("#38bdf8")             # gök mavisi (yerleşikler / etiketler)
        fn_fmt = _fmt("#60a5fa", bold=True)       # mavi (fonksiyon / sınıf adı)
        str_fmt = _fmt("#86efac")                 # yeşil (dizgeler)
        num_fmt = _fmt("#fbbf24")                 # amber (sayılar)
        comment_fmt = _fmt("#64748b", italic=True)  # gri (yorumlar)
        deco_fmt = _fmt("#f472b6")                # pembe (dekoratör / önişlemci / anahtar)
        attr_fmt = _fmt("#93c5fd")                # açık mavi (HTML/CSS/YAML özellikleri)

        lang = self.language

        if lang == "json":
            self._rules.append((re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"(?=\s*:)'), deco_fmt))
            self._rules.append((re.compile(r':\s*("[^"\\]*(?:\\.[^"\\]*)*")'), str_fmt))
            self._rules.append((re.compile(r"\b(?:true|false|null)\b"), kw_fmt))
            self._rules.append((re.compile(r"-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b"), num_fmt))
            return

        if lang == "html":
            self._rules.append((re.compile(r"</?[A-Za-z][A-Za-z0-9:_-]*|/?>"), builtin_fmt))
            self._rules.append((re.compile(r"\b[A-Za-z_:][A-Za-z0-9_.:-]*(?=\s*=)"), attr_fmt))
            self._rules.append((re.compile(r'"[^"]*"|\'[^\']*\''), str_fmt))
            self._rules.append((re.compile(r"<!--.*?-->"), comment_fmt))
            return

        if lang == "css":
            self._rules.append((re.compile(r"[.#][A-Za-z_-][A-Za-z0-9_-]*"), fn_fmt))
            self._rules.append((re.compile(r"\b[a-z-]+(?=\s*:)"), attr_fmt))
            self._rules.append((re.compile(r"#[0-9a-fA-F]{3,8}\b|\b\d+(?:\.\d+)?(?:px|em|rem|%|vh|vw|s|ms)?\b"), num_fmt))
            self._rules.append((re.compile(r'"[^"]*"|\'[^\']*\''), str_fmt))
            self._rules.append((re.compile(r"/\*.*?\*/"), comment_fmt))
            return

        if lang == "yaml":
            self._rules.append((re.compile(r"^[\s-]*([A-Za-z0-9_.-]+)(?=\s*:)"), deco_fmt))
            self._rules.append((re.compile(r"\b(?:true|false|null|yes|no)\b", re.IGNORECASE), kw_fmt))
            self._rules.append((re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|\'[^\']*\''), str_fmt))
            self._rules.append((re.compile(r"\b\d+(?:\.\d+)?\b"), num_fmt))
            self._rules.append((re.compile(r"#[^\n]*"), comment_fmt))
            return

        # Anahtar kelimeler
        kws = _KEYWORDS.get(lang)
        if kws:
            flags = re.IGNORECASE if lang == "sql" else 0
            pat = r"\b(?:" + "|".join(re.escape(k) for k in kws) + r")\b"
            self._rules.append((re.compile(pat, flags), kw_fmt))

        # Yerleşikler
        bins = _BUILTINS.get(lang)
        if bins:
            pat = r"\b(?:" + "|".join(re.escape(b) for b in bins) + r")\b"
            self._rules.append((re.compile(pat), builtin_fmt))

        # Fonksiyon / sınıf tanımları ve çağrıları
        if lang in ("python", "javascript", "cpp", "rust"):
            self._rules.append((re.compile(r"\b(?:def|class|function|fn|struct|enum)\s+([A-Za-z_][A-Za-z0-9_]*)"), fn_fmt))
            self._rules.append((re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?=\s*\()"), fn_fmt))

        # Dekoratörler, önişlemciler ve shell değişkenleri
        if lang == "python":
            self._rules.append((re.compile(r"@[A-Za-z_][A-Za-z0-9_.]*"), deco_fmt))
        elif lang == "cpp":
            self._rules.append((re.compile(r"^\s*#\s*[a-zA-Z_]+"), deco_fmt))
        elif lang == "bash":
            self._rules.append((re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|\$[0-9@*?#!]"), deco_fmt))
            self._rules.append((re.compile(r"(?<!\w)--?[A-Za-z0-9_-]+"), attr_fmt))

        # Sayılar
        self._rules.append((re.compile(r"\b0x[0-9a-fA-F]+\b|\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b"), num_fmt))

        # Dizgeler
        self._rules.append((re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|\'[^\'\\]*(?:\\.[^\'\\]*)*\'|`[^`]*`'), str_fmt))

        # Yorumlar (en sonda uygulanır ki dizge/anahtar kelime üstüne yazsın)
        if lang in ("python", "bash"):
            self._rules.append((re.compile(r"#[^\n]*"), comment_fmt))
        elif lang in ("javascript", "cpp", "rust"):
            self._rules.append((re.compile(r"//[^\n]*"), comment_fmt))
            self._rules.append((re.compile(r"/\*.*?\*/"), comment_fmt))
        elif lang == "sql":
            self._rules.append((re.compile(r"--[^\n]*"), comment_fmt))

    def highlightBlock(self, text: str):
        if not self._rules or not text:
            return
        for pattern, fmt in self._rules:
            for match in pattern.finditer(text):
                grp = 1 if match.lastindex and match.lastindex >= 1 else 0
                start, end = match.span(grp)
                if end > start:
                    self.setFormat(start, end - start, fmt)
