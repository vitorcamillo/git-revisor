"""Corretor em sandbox sem socket: evidência falsa-negativa é descartada."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

_spec = importlib.util.spec_from_file_location("git_revisor", Path(__file__).parent.parent / "git_revisor.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

JSON_ORIGINAL = '{"status": "PASS", "returncode": 0, "reason": "250 testes"}\n'
MD_ORIGINAL = "- Unit: **PASS**, 250 testes.\n"
JSON_FALSO = '{"status": "BLOCKED", "returncode": 1, "reason": "Os 112 erros de socket impedem validar"}\n'
MD_FALSO = "- Unit **BLOCKED**: 112 erros de `java.net.SocketException: Operation not permitted`.\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True,
                          capture_output=True, text=True).stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("x = 1\n")
    evidencias = repo / "docs" / "quality-gate" / "evidencias"
    evidencias.mkdir(parents=True)
    (evidencias / "qg.json").write_text(JSON_ORIGINAL)
    (evidencias / "qg.md").write_text(MD_ORIGINAL)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    _git(repo, "commit", "-qm", "inicial")
    return repo


def test_tarefa_worker_proibe_regravar_evidencia() -> None:
    t = mod.tarefa_worker("x")
    assert "evidência de quality gate" in t
    assert "Operation not permitted" in t


def test_descarta_evidencia_com_bloqueio_de_ambiente(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    evidencias = repo / "docs" / "quality-gate" / "evidencias"
    (evidencias / "qg.json").write_text(JSON_FALSO)
    (evidencias / "qg.md").write_text(MD_FALSO)
    (evidencias / "novo.md").write_text("FAIL: Operation not permitted\n")
    (repo / "src" / "a.py").write_text("x = 2\n")

    restaurados = sorted(mod.descartar_evidencia_de_sandbox(str(repo)))

    assert restaurados == [
        "docs/quality-gate/evidencias/novo.md",
        "docs/quality-gate/evidencias/qg.json",
        "docs/quality-gate/evidencias/qg.md",
    ]
    assert "PASS" in (evidencias / "qg.json").read_text()
    assert "PASS" in (evidencias / "qg.md").read_text()
    assert not (evidencias / "novo.md").exists()
    assert (repo / "src" / "a.py").read_text() == "x = 2\n"
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["src/a.py"]


def test_mantem_ajuste_legitimo_de_evidencia(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    qg = repo / "docs" / "quality-gate" / "evidencias" / "qg.json"
    texto = ('{"status": "PASS", "returncode": 0, "reason": "Os 112 erros de '
             'socket ocorreram na execução anterior; 250 passaram"}\n')
    qg.write_text(texto)

    assert mod.descartar_evidencia_de_sandbox(str(repo)) == []
    assert "execução anterior" in qg.read_text()


def test_mantem_falha_real_na_evidencia(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    qg = repo / "docs" / "quality-gate" / "evidencias" / "qg.json"
    qg.write_text('{"status": "FAIL", "returncode": 1, "reason": "AssertionError em FooTest"}\n')

    assert mod.descartar_evidencia_de_sandbox(str(repo)) == []
    assert "FAIL" in qg.read_text()


def test_marcador_fora_de_evidencia_nao_e_descartado(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    a = repo / "src" / "a.py"
    a.write_text("# FAIL: Operation not permitted\nx = 2\n")

    assert mod.descartar_evidencia_de_sandbox(str(repo)) == []
    assert a.read_text() == "# FAIL: Operation not permitted\nx = 2\n"


def test_tentativa_so_com_evidencia_falsa_nao_commita(tmp_path: Path,
                                                       monkeypatch) -> None:
    repo = _repo(tmp_path)
    avisos = []
    monkeypatch.setattr(mod, "notificar", lambda t, m: avisos.append((t, m)))

    def worker(tarefa, tmp):
        (Path(tmp) / "docs" / "quality-gate" / "evidencias" / "qg.json").write_text(JSON_FALSO)
        return "codex"

    monkeypatch.setattr(mod, "rodar_worker", worker)
    sha = _git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.chdir(repo)
    assert mod.tentativa_correcao(sha, sha, "relatorio", str(repo)) is None
    assert avisos and avisos[-1][0] == "Evidência pendente"


def test_tentativa_commita_codigo_sem_a_evidencia_falsa(tmp_path: Path,
                                                        monkeypatch) -> None:
    repo = _repo(tmp_path)
    avisos = []
    monkeypatch.setattr(mod, "notificar", lambda t, m: avisos.append((t, m)))

    def worker(tarefa, tmp):
        (Path(tmp) / "docs" / "quality-gate" / "evidencias" / "qg.json").write_text(JSON_FALSO)
        (Path(tmp) / "src" / "a.py").write_text("x = 2\n")
        return "codex"

    monkeypatch.setattr(mod, "rodar_worker", worker)
    sha = _git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.chdir(repo)
    novo, familia = mod.tentativa_correcao(sha, sha, "relatorio", str(repo))
    assert familia == "codex"
    assert _git(repo, "diff", "--name-only", sha, novo).split() == ["src/a.py"]
