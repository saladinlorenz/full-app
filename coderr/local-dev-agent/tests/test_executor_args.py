from __future__ import annotations

from agent.executor import ARG_ALIASES, normalize_args, parse_response


# ------------------------------------------------------------- normalize_args


def test_list_files_workspace_becomes_path():
    # Le bug observé : le petit modèle envoie "workspace" au lieu de "path".
    assert normalize_args("list_files", {"workspace": "."}) == {"path": "."}


def test_list_files_dir_aliases():
    assert normalize_args("list_files", {"dir": "src"}) == {"path": "src"}
    assert normalize_args("list_files", {"folder": "src"}) == {"path": "src"}


def test_read_file_file_alias():
    assert normalize_args("read_file", {"file": "main.py"}) == {"path": "main.py"}
    assert normalize_args("read_file", {"filename": "main.py"}) == {"path": "main.py"}


def test_write_file_path_and_content_aliases():
    assert normalize_args("write_file", {"file": "a.py", "text": "x = 1"}) == {
        "path": "a.py",
        "content": "x = 1",
    }


def test_run_shell_command_alias():
    assert normalize_args("run_shell", {"cmd": "ls"}) == {"command": "ls"}


def test_git_commit_message_alias():
    assert normalize_args("git_commit", {"msg": "fix"}) == {"message": "fix"}


def test_canonical_key_is_not_overwritten():
    # Si le modèle envoie les deux, le nom canonique correct gagne.
    result = normalize_args("list_files", {"path": "src", "workspace": "."})
    assert result == {"path": "src"}


def test_unknown_tool_and_args_untouched():
    assert normalize_args("invented_tool", {"whatever": 1}) == {"whatever": 1}
    assert normalize_args("list_files", {}) == {}


def test_every_alias_target_matches_real_signature():
    # Chaque alias pointe vers un argument réellement accepté par l'outil.
    from agent.tools import TOOLS
    import inspect

    for tool, aliases in ARG_ALIASES.items():
        assert tool in TOOLS, f"outil inconnu dans ARG_ALIASES : {tool}"
        parameters = inspect.signature(TOOLS[tool]).parameters
        for alias, canonical in aliases.items():
            assert canonical in parameters, (
                f"{tool} : l'alias '{alias}' pointe vers '{canonical}', "
                f"argument absent de la signature"
            )


# ------------------------------------------------------------ parse + normalize


def test_parsed_action_with_workspace_is_normalized_before_execution():
    answer = 'ACTION:\n{"tool": "list_files", "args": {"workspace": "."}}'
    parsed = parse_response(answer)
    assert len(parsed.actions) == 1
    action = parsed.actions[0]
    action["args"] = normalize_args(action["tool"], action["args"])
    assert action == {"tool": "list_files", "args": {"path": "."}}
