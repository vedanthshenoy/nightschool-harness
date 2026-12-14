import pytest

from nightschool import sandbox


def test_runs_and_syncs(tmp_path):
    (tmp_path / "a.txt").write_text("hi")
    r = sandbox.run(tmp_path, "cat a.txt && echo new > b.txt && rm a.txt")
    assert r.ok and "hi" in r.out
    assert (tmp_path / "b.txt").read_text() == "new\n" and not (tmp_path / "a.txt").exists()


def test_no_windows_drive(tmp_path):
    r = sandbox.run(tmp_path, "ls /mnt/c/Users; ls /home; cat /etc/passwd; cmd.exe /c echo escaped")
    assert not r.ok and "buzzv" not in r.out and "root:" not in r.out
    assert "\nescaped" not in r.out


def test_no_network(tmp_path):
    code = "import socket; socket.create_connection(('1.1.1.1', 443), 5); print('CONNECTED')"
    r = sandbox.run(tmp_path, f'python3 -c "{code}"; python3 -c "import socket; print(socket.gethostbyname(\'example.com\'))"')
    assert not r.ok and "CONNECTED" not in r.out


def test_no_localhost_services(tmp_path):
    """The model server on Windows must not be reachable from student code."""
    r = sandbox.run(tmp_path, "python3 -c \"import socket; print([i[1] for i in socket.if_nameindex()])\"")
    assert "eth0" not in r.out


def test_timeout_and_limits(tmp_path):
    assert sandbox.run(tmp_path, "sleep 30", timeout=2).timed_out
    assert not sandbox.run(tmp_path, "python3 -c \"x=bytearray(3*10**9)\"").ok


def test_harness_is_read_only(tmp_path):
    h = tmp_path / "h"; h.mkdir(); (h / "tools.py").write_text("X=1")
    w = tmp_path / "w"; w.mkdir()
    assert sandbox.run(w, "python3 -c 'import tools; print(tools.X)'", harness=h).ok
    assert not sandbox.run(w, "echo bad > /harness/tools.py", harness=h).ok


def test_symlinks_do_not_come_back(tmp_path):
    sandbox.run(tmp_path, "ln -s /usr/bin/env link; echo ok > real")
    assert (tmp_path / "real").exists() and not (tmp_path / "link").exists()


@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "C:/x", "a/../../x", "", "nul", "a/CON.txt"])
def test_safe_path_refuses(tmp_path, bad):
    with pytest.raises(ValueError):
        sandbox.safe_path(tmp_path, bad)
