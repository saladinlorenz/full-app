from __future__ import annotations

import pytest

from agent import ui
from agent.config import get_settings
from agent.tools import files


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setattr(ui, "confirm", lambda action: True)
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def test_safe_path_inside_workspace(workspace):
    target = files.safe_path("dossier/fichier.txt")
    assert target.is_relative_to(workspace)


def test_safe_path_rejects_dotdot_escape(workspace):
    with pytest.raises(ValueError, match="hors de WORKSPACE_ROOT"):
        files.safe_path("../secret.txt")


def test_safe_path_rejects_outside_absolute(workspace):
    outside = str(workspace.parent / "autre" / "fichier.txt")
    with pytest.raises(ValueError, match="hors de WORKSPACE_ROOT"):
        files.safe_path(outside)


def test_write_and_read_roundtrip(workspace):
    result = files.write_file("app/hello.py", "print('bonjour')")
    assert "Fichier écrit" in result
    assert files.read_file("app/hello.py") == "print('bonjour')"


def test_read_missing_file(workspace):
    assert files.read_file("absent.txt").startswith("ERREUR")


def test_create_file_fails_if_exists(workspace):
    files.write_file("deja.txt", "x")
    assert files.create_file("deja.txt", "y").startswith("ERREUR")


def test_append_file(workspace):
    files.write_file("log.txt", "ligne1\n")
    files.append_file("log.txt", "ligne2\n")
    assert files.read_file("log.txt") == "ligne1\nligne2\n"


def test_delete_file(workspace):
    files.write_file("tmp.txt", "x")
    assert "supprimé" in files.delete_file("tmp.txt")
    assert not (workspace / "tmp.txt").exists()


def test_delete_workspace_root_blocked(workspace):
    result = files.delete_file(str(workspace))
    assert result.startswith("ERREUR")
    assert workspace.exists()


def test_rename_file(workspace):
    files.write_file("avant.txt", "contenu")
    files.rename_file("avant.txt", "apres.txt")
    assert files.read_file("apres.txt") == "contenu"
    assert files.read_file("avant.txt").startswith("ERREUR")


def test_search_in_files(workspace):
    files.write_file("src/code.py", "def fonction_magic():\n    pass\n")
    results = files.search_in_files("magic")
    assert "code.py:1" in results


def test_search_in_files_no_result(workspace):
    files.write_file("a.txt", "rien")
    assert files.search_in_files("introuvable").startswith("Aucun")


def test_project_tree(workspace):
    files.write_file("sous/b.txt", "x")
    tree = files.get_project_tree()
    assert "sous/" in tree
    assert "b.txt" in tree


def test_binary_file_rejected(workspace):
    (workspace / "binaire.bin").write_bytes(b"\x00\x01\x02\x03")
    result = files.read_file("binaire.bin")
    assert "ERREUR" in result or "binaire" in result.lower()


def test_str_replace_simple(workspace):
    files.write_file("app.py", "a = 1\n")
    result = files.str_replace("app.py", "a = 1", "a = 2")
    assert "Remplacement appliqué" in result
    assert files.read_file("app.py") == "a = 2\n"


def test_str_replace_multiline(workspace):
    files.write_file("app.py", "def f():\n    return 1\n\n\nother = 3\n")
    result = files.str_replace("app.py", "def f():\n    return 1", "def f():\n    return 2")
    assert "Remplacement appliqué" in result
    assert files.read_file("app.py") == "def f():\n    return 2\n\n\nother = 3\n"


def test_str_replace_delete_with_empty_new_text(workspace):
    files.write_file("app.py", "keep = 1\ndrop = 2\n")
    result = files.str_replace("app.py", "drop = 2\n", "")
    assert "Remplacement appliqué" in result
    assert files.read_file("app.py") == "keep = 1\n"


def test_str_replace_not_found_leaves_file_untouched(workspace):
    files.write_file("app.py", "a = 1\n")
    result = files.str_replace("app.py", "a = 999", "a = 2")
    assert result.startswith("ERREUR")
    assert "introuvable" in result
    assert files.read_file("app.py") == "a = 1\n"


def test_str_replace_not_unique_leaves_file_untouched(workspace):
    files.write_file("app.py", "a = 1\nb = 1\n")
    result = files.str_replace("app.py", "= 1", "= 2")
    assert result.startswith("ERREUR")
    assert "unique" in result
    assert files.read_file("app.py") == "a = 1\nb = 1\n"


def test_str_replace_missing_file(workspace):
    result = files.str_replace("absent.py", "a", "b")
    assert result.startswith("ERREUR")
    assert "introuvable" in result


def test_str_replace_registered_as_tool():
    from agent.tools import TOOLS

    assert "str_replace" in TOOLS


def test_str_replace_normalizes_crlf_and_preserves_endings(workspace):
    (workspace / "app.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    result = files.str_replace("app.py", "a = 1\nb = 2", "a = 9\nb = 2")
    assert "Remplacement appliqué" in result
    assert (workspace / "app.py").read_bytes() == b"a = 9\r\nb = 2\r\n"


def test_str_replace_ignores_leading_indentation_when_unique(workspace):
    files.write_file("app.py", "def f():\n    return 1\n")
    result = files.str_replace("app.py", "        return 1", "    return 2")
    assert "Remplacement appliqué" in result
    assert "ignorant l'indentation" in result
    assert files.read_file("app.py") == "def f():\n    return 2\n"


def test_str_replace_indentation_fallback_ambiguous_fails(workspace):
    files.write_file("app.py", "foo()\n    foo()\n")
    result = files.str_replace("app.py", "\tfoo()", "bar()")
    assert result.startswith("ERREUR")
    assert "unique" in result
    assert files.read_file("app.py") == "foo()\n    foo()\n"


def test_str_replace_rejects_oversized_text(workspace):
    files.write_file("app.py", "a = 1\n")
    result = files.str_replace("app.py", "x" * 4001, "y")
    assert result.startswith("ERREUR")
    assert "write_file" in result
    assert files.read_file("app.py") == "a = 1\n"


def test_str_replace_returns_diff(workspace):
    files.write_file("app.py", "a = 1\n")
    result = files.str_replace("app.py", "a = 1", "a = 2")
    assert "-a = 1" in result
    assert "+a = 2" in result


