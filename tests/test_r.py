from pathlib import Path

import pytest

from dryer.astnorm import normalize
from dryer.cli import run
from dryer.discover import is_test_file, iter_source_files, language_of
from dryer.extract import entries_in_source
from dryer.scan import find_duplicates, scan_files
from dryer.shape import pr
from dryer.treesitter import parse


def write_source(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def pairs(root: Path):
    files = sorted(path for path in root.rglob("*") if path.is_file())
    entries, warnings = scan_files(files, root, min_lines=1, min_nodes=1)
    assert warnings == []
    return find_duplicates(entries, threshold=0.99)


def _scored(tmp_path, left: str, right: str) -> float:
    write_source(tmp_path, "left.R", left)
    write_source(tmp_path, "right.R", right)
    files = sorted(tmp_path.glob("*.R"))
    entries, warnings = scan_files(files, tmp_path, min_lines=1, min_nodes=1)
    assert warnings == []
    found = find_duplicates(entries, threshold=0.0)
    assert len(found) == 1
    return found[0].score


def _spans(source: str):
    entries = entries_in_source("r", source, "demo.R", "demo.R")[0]
    return [(entry.start_line, entry.end_line) for entry in entries]


def _printed(source: str, language: str = "r") -> str:
    data, tree = parse(source, language)
    return pr(normalize(tree.root_node, data, language))


R_LEFT = """\
alpha <- function(xs) {
  ys <- Filter(is_odd, xs)
  Map(inc, ys)
}
"""

R_RIGHT = """\
beta <- function(items) {
  kept <- Filter(is_even, items)
  Map(dec, kept)
}
"""


def test_renamed_locals_in_r_functions_match(tmp_path):
    write_source(tmp_path, "left.R", R_LEFT)
    write_source(tmp_path, "right.R", R_RIGHT)
    found = pairs(tmp_path)
    assert [(item.language, item.left.file, item.right.file, item.score) for item in found] == [
        ("r", "left.R", "right.R", 1.0)
    ]


def test_left_arrow_and_equals_assign_alike(tmp_path):
    assert _scored(
        tmp_path,
        R_LEFT,
        "beta = function(items) {\n  kept = Filter(is_even, items)\n  Map(dec, kept)\n}\n",
    ) == 1.0


def test_superassignment_is_not_plain_assignment(tmp_path):
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  total <- xs\n}\n",
        "beta <- function(items) {\n  total <<- items\n}\n",
    ) < 1.0


def test_a_backslash_lambda_is_a_function(tmp_path):
    assert _scored(
        tmp_path,
        "alpha <- function(xs) Map(inc, xs)\n",
        "beta <- \\(items) Map(dec, items)\n",
    ) == 1.0


def test_a_different_r_callee_lowers_the_score(tmp_path):
    assert _scored(
        tmp_path,
        R_LEFT,
        "beta <- function(items) {\n  kept <- Reduce(is_even, items)\n  lapply(kept, dec)\n}\n",
    ) < 1.0


def test_an_r_method_name_stays_and_the_field_name_does_not(tmp_path):
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  xs$total + xs@count\n}\n",
        "beta <- function(items) {\n  items$amount + items@size\n}\n",
    ) == 1.0
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  self$store$get(xs)\n}\n",
        "beta <- function(items) {\n  private$cache$get(items)\n}\n",
    ) == 1.0
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  self$store$get(xs)\n}\n",
        "beta <- function(items) {\n  self$store$put(items)\n}\n",
    ) < 1.0


def test_a_namespaced_call_keeps_the_package_and_the_function(tmp_path):
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  stats::median(xs, na.rm = TRUE)\n}\n",
        "beta <- function(items) {\n  stats::median(items, na.rm = FALSE)\n}\n",
    ) == 1.0
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  stats::median(xs)\n}\n",
        "beta <- function(items) {\n  robust::median(items)\n}\n",
    ) < 1.0


def test_r_infix_operators_and_pipes_stay(tmp_path):
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  xs %in% keep\n}\n",
        "beta <- function(items) {\n  items %in% wanted\n}\n",
    ) == 1.0
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  xs %in% keep\n}\n",
        "beta <- function(items) {\n  items %>% wanted\n}\n",
    ) < 1.0
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  xs %>% sort()\n}\n",
        "beta <- function(items) {\n  items |> sort()\n}\n",
    ) < 1.0
    assert _scored(
        tmp_path,
        "alpha <- function(xs) {\n  xs[1:3]\n}\n",
        "beta <- function(items) {\n  items[1 * 3]\n}\n",
    ) < 1.0


def test_r_literals_and_formulas_normalize(tmp_path):
    printed = _printed('f <- function() {\n  c(NA, NA_integer_, Inf, NaN, NULL, TRUE, 2i, 1L, 1.5, "s")\n}\n')
    assert printed.count(":literal") == 10
    assert "NA" not in printed
    assert _scored(
        tmp_path,
        "alpha <- function(d) {\n  lm(y ~ x + z, data = d)\n}\n",
        "beta <- function(frame) {\n  lm(out ~ a + b, data = frame)\n}\n",
    ) == 1.0


def _shape(source: str) -> str:
    return _printed(source + "\n")


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("`foo`(x)", "foo(x)"),
        ('"foo"(x)', "foo(x)"),
        ('r"(foo)"(x)', "foo(x)"),
        ("R'--[foo]--'(x)", "foo(x)"),
        ('r"{foo}"(x)', "foo(x)"),
        (r'"a\"b"(x)', "`a\"b`(x)"),
        (r"`a\`b`(x)", r"'a`b'(x)"),
        (r'"a\\b"(x)', r'r"(a\b)"(x)'),
        ("r(x)", "`r`(x)"),
        ("x$`f`(1)", "x$f(1)"),
        ('a::"b"(x)', "a::b(x)"),
        ("1 -> x", "x <- 1"),
        ("1 ->> x", "x <<- 1"),
        ("( # why\n  x)", "(x)"),
        ('list("a" = 1)', "list(a = 1)"),
        ("`...`", "..."),
        ("x$`...`", "x$..."),
        ("x$`...`(1)", "x$...(1)"),
        ("x[]", "x[ ]"),
    ],
)
def test_two_spellings_r_reads_as_one_are_one_shape(left, right):
    assert _shape(left) == _shape(right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("x[i, ]", "x[, i]"),
        ("x[i, ]", "x[i]"),
        ("x[1, , ]", "x[1, ]"),
        ("f(, )", "f()"),
        ("x$a", "x@a"),
        ("a::b(x)", "a:::b(x)"),
        ("f(a = 1)", "f(1)"),
        ("x <<- 1", "x <- 1"),
    ],
)
def test_two_calls_r_keeps_apart_are_two_shapes(left, right):
    assert _shape(left) != _shape(right)


@pytest.mark.parametrize(
    ("source", "warning"),
    [
        ("f <- function(x) x\n", None),
        ("f <- function(x) x; g <- 1\n", None),
        ("a # one\nb\n", None),
        ("f <- 1\ng <- (x) log1p(x)\n", "2: R cannot read this line"),
        ("f <- function(x) {\n  a b\n}\n", "2: R cannot read this line"),
        ("x <- 1\nf <- function(x {\n  x\n}\n", "2: R cannot read this line"),
        ("f <- function(x) {\n  x\n", "3: R cannot read this line"),
    ],
)
def test_broken_r_is_reported_with_its_line(source, warning):
    assert entries_in_source("r", source, "demo.R", "demo.R")[1] == warning


def test_forms_in_a_broken_r_file_are_still_compared():
    entries, warning = entries_in_source("r", R_LEFT + "a b\n", "demo.R", "demo.R")
    assert [(entry.start_line, entry.end_line) for entry in entries] == [(1, 4)]
    assert warning == "5: R cannot read this line"


def test_commas_are_not_nodes():
    assert "comma" not in _printed("f <- function(a, b) g(a, b, c)\n")


def test_r_only_operators_leave_other_languages_alone():
    go = _printed("package demo\n\nfunc alpha(ch chan int) {\n\tch <- 1\n}\n", "go")
    assert '"<-"' not in go
    rust = _printed("fn alpha() -> i32 {\n    1\n}\n", "rust")
    assert '"->"' not in rust
    assert '"="' in _printed("x <- 1\n")


def test_the_normalized_tree_of_a_small_r_function():
    assert _shape("f <- function(x, n = 2, ...) x$a[n, ]") == (
        "[:program [:binary_operator :symbol [:symbol \"=\"] [:function_definition "
        "[:parameters [:parameter :symbol] [:parameter :symbol [:symbol \"=\"] :literal] [:parameter [:dots]]] "
        "[:subset [:extract_operator :symbol :symbol] [:arguments [:argument :symbol] :empty]]]]]"
    )


def test_a_string_of_dots_is_a_literal():
    assert _shape('f("...")') == '[:program [:call [:symbol "f"] [:arguments [:argument :literal]]]]'


def test_a_name_in_parentheses_stays_only_when_it_is_called():
    assert _shape("1 + (x)") == _shape("1 + (y)")
    assert _shape("(f)(x)") == _shape("f(x)")
    assert _shape("(a::b)(x)") == _shape("a::b(x)")


def test_a_name_on_its_own_is_not_kept():
    data, tree = parse("x\n", "r")
    assert pr(normalize(tree.root_node.named_children[0], data, "r")) == ":symbol"


def test_each_top_level_r_function_is_one_form():
    source = """\
alpha <- function(xs) {
  helper <- function(x) x + 1
  lapply(xs, function(x) helper(x))
}

beta = function(ys) ys
"""
    assert _spans(source) == [(1, 4), (6, 6)]


def test_r6_and_list_methods_are_forms_and_the_class_is_not():
    source = """\
Store <- R6::R6Class("Store",
  public = list(
    items = NULL,
    get = function(key) {
      self$items[[key]]
    },
    put = function(key, value) self$items[[key]] <- value
  )
)
"""
    assert _spans(source) == [(4, 6), (7, 7)]


def test_a_form_starts_at_its_name_when_the_function_is_on_a_later_line():
    assert _spans("alpha <-\n  function(x) {\n    x\n  }\n") == [(1, 4)]
    assert _spans('R6Class("A", list(\n  get =\n    function(key) key\n))\n') == [(2, 3)]


def test_an_operator_that_does_not_assign_is_not_a_binding():
    assert _spans("1 +\n  function(x) {\n    x\n  }\n") == [(2, 4)]


def test_an_unnamed_function_is_its_own_form():
    assert _spans("(\n  function(x) x\n)(1)\n") == [(2, 2)]
    assert _spans("function(x) x\n") == [(1, 1)]


def test_methods_built_inside_a_function_stay_in_that_function():
    source = """\
make_shape <- function(kind) {
  list(
    area = function(size) shape_area(kind, size),
    label = function(size, unit) base::paste(size, unit)
  )
}
"""
    assert _spans(source) == [(1, 6)]


def test_a_function_passed_at_file_scope_is_a_form():
    source = """\
setMethod("show", "Store", function(object) {
  cat(object@name)
})
"""
    assert _spans(source) == [(1, 3)]


def test_r6_methods_match_their_renamed_copies(tmp_path):
    write_source(
        tmp_path,
        "left.R",
        """\
Left <- R6::R6Class("Left", public = list(
  push = function(name, item) {
    if (!is.character(item$label)) stop("bad")
    self$items[[name]] <- item
    invisible(self)
  }
))
""",
    )
    write_source(
        tmp_path,
        "right.R",
        """\
Right <- R6::R6Class("Right", public = list(
  add = function(key, page) {
    if (!is.character(page$title)) stop("nope")
    self$pages[[key]] <- page
    invisible(self)
  }
))
""",
    )
    found = pairs(tmp_path)
    assert [(item.left.file, item.left.start_line, item.right.file, item.score) for item in found] == [
        ("left.R", 2, "right.R", 1.0)
    ]


def test_r_language_detection_and_test_files(tmp_path):
    assert language_of("R/model.R") == "r"
    assert language_of("scripts/run.r") == "r"
    assert language_of("vignettes/intro.Rmd") is None
    assert is_test_file("tests/testthat/test-model.R")
    assert is_test_file("test_model.r")
    assert is_test_file("test-model.R")
    assert not is_test_file("R/testing.R")
    assert not is_test_file("scripts/latest-model.R")
    write_source(tmp_path, "R/model.R", R_LEFT)
    write_source(tmp_path, "R/test-model.R", R_LEFT)
    write_source(tmp_path, "renv/activate.R", R_LEFT)
    write_source(tmp_path, "packrat/init.R", R_LEFT)
    write_source(tmp_path, "tests/testthat/helper.R", R_LEFT)
    found = iter_source_files([tmp_path])
    assert [path.relative_to(tmp_path.resolve()).as_posix() for path in found] == ["R/model.R", "R/test-model.R"]


def test_a_file_named_test_in_a_package_r_directory_is_production_code():
    # shiny ships testServer() in R/test-server.R.
    assert not is_test_file("shiny/R/test-server.R")
    assert not is_test_file("R/test_model.r")
    assert is_test_file("shiny/r/test-server.R")
    assert is_test_file("shiny/R/tests/test-server.R")
    assert is_test_file("tests/R/test-server.R")
    assert is_test_file("R/test_model.py")


def test_r_and_python_copies_are_not_compared(tmp_path):
    write_source(tmp_path, "left.R", R_LEFT)
    write_source(tmp_path, "right.py", "def beta(items):\n    kept = Filter(is_even, items)\n    return Map(dec, kept)\n")
    assert pairs(tmp_path) == []


def test_help_names_r(capsys):
    assert run(["--help"]) == 0
    out = capsys.readouterr().out
    assert "R (.R .r)" in out
    assert "test-*.R" in out
    assert "renv" in out


# Every kind the R grammar can produce, sorted by what the normalizer does with
# it. A grammar upgrade that adds a kind fails the first test until the new
# kind is placed here and given a deliberate treatment.
R_OPERATORS = {
    "!", "!=", "&", "&&", "*", "**", "+", "-", "->", "->>", "/", ":", ":=", "<",
    "<-", "<<-", "<=", "=", "==", ">", ">=", "?", "^", "|", "|>", "||", "~",
}
R_SPELLED = {"special"}
R_LITERALS = {"complex", "false", "float", "inf", "integer", "na", "nan", "null", "string", "true"}
R_NAMES = {"identifier"}
R_STRUCTURE = {
    "argument", "arguments", "binary_operator", "braced_expression", "break", "call",
    "dot_dot_i", "dots", "extract_operator", "for_statement", "function_definition",
    "if_statement", "namespace_operator", "next", "parameter", "parameters",
    "parenthesized_expression", "program", "repeat_statement", "subset", "subset2",
    "unary_operator", "while_statement",
}
R_DROPPED = {
    "comment", "comma", "$", "(", ")", "::", ":::", "@", "[", "[[", "\\", "]", "]]",
    "else", "for", "function", "if", "in", "repeat", "while", "{", "}",
}
R_INSIDE_LITERALS = {
    "escape_sequence", "string_open", "string_close", "string_content",
    "L", "i", "NA", "NA_character_", "NA_complex_", "NA_integer_", "NA_real_",
}
R_BUCKETS = [R_OPERATORS, R_SPELLED, R_LITERALS, R_NAMES, R_STRUCTURE, R_DROPPED, R_INSIDE_LITERALS]


def _r_grammar_kinds() -> set[str]:
    from tree_sitter_language_pack import get_language

    from dryer.treesitter import parser_for

    parser_for("r")
    grammar = get_language("r")
    return {
        grammar.node_kind_for_id(kind)
        for kind in range(grammar.node_kind_count)
        if grammar.node_kind_is_visible(kind)
    }


def test_every_r_grammar_kind_has_a_treatment():
    placed = set().union(*R_BUCKETS)
    assert sum(len(bucket) for bucket in R_BUCKETS) == len(placed)
    assert _r_grammar_kinds() == placed


def test_each_r_kind_is_treated_as_its_bucket_says():
    from dryer import astnorm

    spelled = astnorm._LANGUAGE_OPERATORS["r"]
    assert all(kind in spelled or kind in astnorm._OPERATORS for kind in R_OPERATORS)
    assert R_SPELLED <= astnorm._TEXT_SYMBOLS
    assert R_LITERALS <= astnorm._LITERALS
    assert R_NAMES <= astnorm._IDENTIFIERS
    kept = astnorm._OPERATORS | set(spelled) | astnorm._TEXT_SYMBOLS
    leaves = astnorm._LITERALS | astnorm._IDENTIFIERS | astnorm._SKIP
    assert not R_STRUCTURE & (kept | leaves)
    assert not R_DROPPED & (kept | astnorm._LITERALS | astnorm._IDENTIFIERS)
    assert {"comment", "comma"} <= astnorm._SKIP


def test_every_r_operator_reaches_the_fingerprint():
    for operator in sorted(R_OPERATORS - {"!", "-", "+", "~", "?"}):
        printed = _printed(f"f <- function(a, b) {{\n  a {operator} b\n}}\n")
        spelled = {"<-": "=", "->": "=", "->>": "<<-", "**": "^"}.get(operator, operator)
        assert f'[:symbol "{spelled}"]' in printed, operator
    for operator in ["!", "-", "+", "~", "?"]:
        assert f'[:symbol "{operator}"]' in _printed(f"f <- function(a) {{\n  {operator}a\n}}\n"), operator
    assert '[:symbol "%o%"]' in _printed("f <- function(a, b) a %o% b\n")
