"""Testes R20: fila por ordem de chegada no lock de checks.

A retentativa de push entra na fila com a hora do pedido original; quem
chegou primeiro e ainda está vivo passa na frente, e quem não está na fila
(suíte em fundo, check rápido) cede a quem está. Ficha de processo morto ou
de pid reciclado não trava a fila.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

_ARQUIVO = Path(__file__).parent.parent / "git_revisor.py"
_spec = importlib.util.spec_from_file_location("git_revisor_r20", _ARQUIVO)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Roda git no repositório de teste e devolve o processo."""
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True)


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repositório git temporário, estado do lock isolado em tmp_path."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("REVISOR_FILA_DESDE", raising=False)
    monkeypatch.delenv("REVISOR_RETENTATIVA", raising=False)
    caminho = tmp_path / "repo"
    caminho.mkdir()
    _git(caminho, "init", "-q")
    _git(caminho, "config", "user.email", "teste@exemplo.invalid")
    _git(caminho, "config", "user.name", "Teste")
    _git(caminho, "config", "revisor.enabled", "false")
    monkeypatch.chdir(caminho)
    return caminho


def _ficha(desde: float, pid: int, inicio: object = ...) -> Path:
    """Grava uma ficha da fila para `pid` (starttime real por padrão)."""
    pasta = mod.pasta_fila_checks()
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / str(pid)
    valor = mod.inicio_processo(pid) if inicio is ... else inicio
    arq.write_text(json.dumps({"desde": desde, "inicio": valor}),
                   encoding="utf-8")
    return arq


class _Vivo:
    """Processo vivo de teste; mata e espera no finally."""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(["sleep", "30"])

    def __enter__(self) -> "_Vivo":
        return self

    def __exit__(self, *_exc: object) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()


def _apagar(p: Path) -> None:
    """Remove a ficha, se existir."""
    try:
        p.unlink()
    except OSError:
        pass


# ------------------------------------------------------- primeiro_da_fila

def test_primeiro_da_fila_respeita_vivo_e_apaga_morto(repo: Path) -> None:
    """Ficha viva mais antiga barra; pid morto não barra e é apagado."""
    with _Vivo() as vivo:
        antiga = _ficha(1.0, vivo.proc.pid)
        assert mod.primeiro_da_fila(None) is False
        assert antiga.exists()
        vivo.proc.kill()
        vivo.proc.wait()
        assert mod.primeiro_da_fila(None) is True
        assert not antiga.exists()


def test_ficha_com_inicio_errado_e_ignorada_e_apagada(repo: Path) -> None:
    """Pid reciclado (starttime gravado diferente do real) não conta."""
    arq = _ficha(1.0, os.getpid(), inicio="0")
    assert mod.primeiro_da_fila(None) is True
    assert not arq.exists()


# ----------------------------------------------------- trava_vaga_checks

def test_vaga_espera_ficha_mais_antiga_e_libera_depois(repo: Path) -> None:
    """Fila viva mais antiga segura a vaga; apagada, a vaga é liberada."""
    with _Vivo() as vivo:
        antiga = _ficha(1.0, vivo.proc.pid)
        minha = mod.entrar_fila_checks(10.0)
        assert minha is not None
        try:
            with mod.trava_vaga_checks(0.5, fila=minha) as livre:
                assert livre is False
            vivo.proc.kill()
            vivo.proc.wait()
            with mod.trava_vaga_checks(0.5, fila=minha) as livre:
                assert livre is True
        finally:
            _apagar(minha)
            _apagar(antiga)


def test_ficha_publicada_entre_consulta_e_flock(repo, monkeypatch):
    flock = mod.fcntl.flock
    ficha = None

    def disputar(arq, modo):
        nonlocal ficha
        if ficha is None:
            ficha = mod.entrar_fila_checks(1.0)
            assert ficha is not None
        return flock(arq, modo)

    monkeypatch.setattr(mod.fcntl, "flock", disputar)
    with mod.trava_vaga_checks(0) as livre:
        assert not livre
        with mod.trava_vaga_checks(0, fila=ficha) as prioritaria:
            assert prioritaria


def test_sem_ficha_cede_a_quem_esta_na_fila(repo: Path) -> None:
    """Quem não está na fila cede a ficha viva; sem ninguém, pega a vaga."""
    with _Vivo() as vivo:
        antiga = _ficha(1.0, vivo.proc.pid)
        try:
            with mod.trava_vaga_checks(0.5) as livre:
                assert livre is False
            vivo.proc.kill()
            vivo.proc.wait()
            with mod.trava_vaga_checks(0.5) as livre:
                assert livre is True
        finally:
            _apagar(antiga)


def test_trava_checks_remove_a_propria_ficha(repo: Path) -> None:
    """A ficha <pid> some dentro e depois do with que conseguiu a vaga."""
    propria = mod.pasta_fila_checks() / str(os.getpid())
    with mod.trava_checks() as livre:
        assert livre is True
        assert not propria.exists()
    assert not propria.exists()


# ------------------------------------------------ espera e desde da fila

def test_espera_checks_da_retentativa(repo: Path,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """Retentativa espera 90 min por padrão; config e inválido mudam."""
    monkeypatch.setenv("REVISOR_RETENTATIVA", "1")
    assert mod.espera_checks() == 90 * 60
    _git(repo, "config", "revisor.retentarEsperaLockMin", "120")
    assert mod.espera_checks() == 7200
    _git(repo, "config", "revisor.retentarEsperaLockMin", "5")
    assert mod.espera_checks() == mod.TEMPO_ESPERA_CHECK
    for invalido in ("lixo", "NaN", "inf", "-inf"):
        _git(repo, "config", "revisor.retentarEsperaLockMin", invalido)
        assert mod.espera_checks() == 90 * 60


def test_desde_fila_env_valido_ou_agora(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Env válido é devolvido; futuro, negativo ou lixo valem agora."""
    monkeypatch.setenv("REVISOR_FILA_DESDE", "123.5")
    assert mod.desde_fila() == 123.5
    for invalido in (str(time.time() + 1000), "-1", "lixo"):
        monkeypatch.setenv("REVISOR_FILA_DESDE", invalido)
        assert abs(mod.desde_fila() - time.time()) < 2


def test_zumbi_nao_bloqueia_fila(repo):
    with subprocess.Popen(["true"]) as filho:
        os.waitid(os.P_PID, filho.pid, os.WEXITED | os.WNOWAIT)
        ficha = _ficha(1, filho.pid)
        assert mod.estado_processo(filho.pid) == "Z"
        assert mod.primeiro_da_fila(None)
        assert not ficha.exists()


def test_qa_cede_a_ficha_viva(repo, monkeypatch):
    monkeypatch.setattr(mod, "qa_local_lock_s", lambda: 0)
    with _Vivo() as vivo:
        _ficha(1, vivo.proc.pid)
        with mod.instancia_local_qa("a" * 40, str(repo), {}) as info:
            assert "lock de checks ocupado" in info["motivo"]


def test_publicacao_concorrente(repo, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    escrevendo, continuar = Event(), Event()
    original = mod.json.dump

    def pausa(*args, **kwargs):
        escrevendo.set()
        assert continuar.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(mod.json, "dump", pausa)
    with ThreadPoolExecutor(1) as pool:
        resultado = pool.submit(mod.entrar_fila_checks, 1)
        try:
            assert escrevendo.wait(5)
            with mod.trava_vaga_checks(0) as livre:
                assert livre
        finally:
            continuar.set()
        ficha = resultado.result()
        assert ficha and ficha.exists()
        assert not mod.primeiro_da_fila(None)
