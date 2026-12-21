"""The owner instructions in G4_HOST_EVIDENCE.md for drafting and installing the approval file: no destructive or sloppy shell."""
import pathlib
import re
import subprocess

DOC = (pathlib.Path(__file__).resolve().parents[2] / "deploy/contabo/G4_HOST_EVIDENCE.md").read_text()
SECTION = DOC.split("## Drafting the approval file", 1)[1].split("## Still not covered", 1)[0]
BLOCKS = re.findall(r"```bash\n(.*?)```", SECTION, re.S)


def test_the_blocks_are_valid_bash_and_each_fails_closed():
    assert len(BLOCKS) == 3
    for block in BLOCKS:
        assert block.startswith("set -euo pipefail")
        assert subprocess.run(["bash", "-n"], input=block, text=True, capture_output=True).returncode == 0


def test_no_destructive_or_sloppy_commands():
    code = "\n".join(BLOCKS)
    for banned in ("|| true", "rm -rf", "git pull", "--force", " mv ", "chmod 777", "cp -f"):
        assert banned not in code, banned
    assert not re.search(r"(?<!\")<[a-z][^>\n]*>(?!\")", code.replace('"<', '').replace('>"', '')), "unquoted angle-bracket placeholder"
    for line in code.splitlines():
        for m in re.finditer(r"<[^>\n]+>", line):
            assert line[:m.start()].count('"') % 2 == 1, line                                  # every placeholder sits inside double quotes


def test_the_clone_is_pinned_and_the_install_never_overwrites():
    code = "\n".join(BLOCKS)
    assert 'checkout -q --detach "$COMMIT"' in code and 'test "$(git -C "$WORK/repo" rev-parse HEAD)" = "$COMMIT"' in code
    assert "mktemp -d" in code
    assert 'if [ -e "$DEST" ] || [ -L "$DEST" ]' in code
    assert 'TEMP="$(mktemp "$PARENT/.management-exception.XXXXXX")"' in code
    assert 'install -o root -g root -m 0400 -- "$DRAFT" "$TEMP"' in code
    assert 'ln -T -- "$TEMP" "$DEST"' in code
    assert 'trap \'rm -f -- "$TEMP"\' EXIT' in code
    assert 'test ! -L "$DIR"' in code and '8#$MODE & 022' in code
    assert 'management_inventory.py" --write "$WORK/proposal.json"' in code
    assert 'olbos-management-proposal-dac3616a.json' not in code
    assert "--expect-proposal-digest" in code and "--expect-cron-sha256" in code


def test_a_failed_test_before_and_and_does_not_stop_a_set_e_script():
    for line in "\n".join(BLOCKS).splitlines():
        assert not (line.lstrip().startswith("test ") and "&&" in line), line


def _install_fixture(tmp_path, race="", existing=None, insecure=False):
    """Execute the documented publish block on a disposable directory, never /etc."""
    import os
    parent = tmp_path / "olbos"
    parent.mkdir(mode=0o700)
    if insecure:
        parent.chmod(0o777)
    draft = tmp_path / "draft.json"
    draft.write_text("reviewed draft")
    dest = parent / "management-exception.json"
    if existing == "file":
        dest.write_text("existing")
    elif existing == "symlink":
        dest.symlink_to(tmp_path / "missing")
    elif existing == "directory":
        dest.mkdir()
    code = BLOCKS[2].replace('DRAFT="<the draft path printed above>"', f'DRAFT="{draft}"')
    code = code.replace('/etc/olbos', str(parent)).replace('for DIR in /etc ', f'for DIR in "{tmp_path}" ')
    code = code.replace('test "$(id -u)" = 0', f'test "$(id -u)" = {os.getuid()}')
    code = code.replace('test "$(stat -c \'%u\' "$DIR")" = 0', f'test "$(stat -c \'%u\' "$DIR")" = {os.getuid()}')
    code = code.replace("install -o root -g root -m 0400", "install -m 0400")
    # Inject a deterministic contender after the existence check and before publication.
    code = code.replace('ln -T -- "$TEMP" "$DEST"', race + '\nln -T -- "$TEMP" "$DEST"')
    result = subprocess.run(["bash", "-c", code], text=True, capture_output=True)
    assert not list(parent.glob(".management-exception.*"))
    return result, dest


def test_atomic_publication_success(tmp_path):
    result, dest = _install_fixture(tmp_path)
    assert result.returncode == 0, result.stderr
    assert dest.read_text() == "reviewed draft"
    assert dest.stat().st_mode & 0o777 == 0o400


def test_existing_approval_file_is_never_replaced(tmp_path):
    result, dest = _install_fixture(tmp_path, existing="file")
    assert result.returncode != 0 and dest.read_text() == "existing"


def test_existing_dangling_symlink_is_never_replaced(tmp_path):
    result, dest = _install_fixture(tmp_path, existing="symlink")
    assert result.returncode != 0 and dest.is_symlink() and not dest.exists()


def test_existing_directory_is_never_modified(tmp_path):
    result, dest = _install_fixture(tmp_path, existing="directory")
    assert result.returncode != 0 and dest.is_dir() and not list(dest.iterdir())


def test_atomic_publication_refuses_racing_file(tmp_path):
    result, dest = _install_fixture(tmp_path, race='printf contender > "$DEST"')
    assert result.returncode != 0 and dest.read_text() == "contender"


def test_atomic_publication_refuses_racing_symlink(tmp_path):
    result, dest = _install_fixture(tmp_path, race='ln -s -- "$DRAFT.missing" "$DEST"')
    assert result.returncode != 0 and dest.is_symlink() and not dest.exists()


def test_atomic_publication_refuses_racing_directory(tmp_path):
    result, dest = _install_fixture(tmp_path, race='mkdir -- "$DEST"')
    assert result.returncode != 0 and dest.is_dir() and not list(dest.iterdir())


def test_untrusted_parent_refuses(tmp_path):
    result, dest = _install_fixture(tmp_path, insecure=True)
    assert result.returncode != 0 and not dest.exists()
