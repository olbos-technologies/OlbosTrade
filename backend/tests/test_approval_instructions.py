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
    assert 'if [ -e "$DEST" ] || [ -L "$DEST" ]' in code and code.index("if [ -e") < code.index("install -o root -g root -m 0400")
    assert "--expect-proposal-digest" in code and "--expect-cron-sha256" in code


def test_a_failed_test_before_and_and_does_not_stop_a_set_e_script():
    for line in "\n".join(BLOCKS).splitlines():
        assert not (line.lstrip().startswith("test ") and "&&" in line), line
