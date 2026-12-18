"""Testes unitários complementares do estado publicado pelo git-revisor."""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "git_revisor_estado_unit", Path(__file__).parent.parent / "git_revisor.py")
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


@pytest.fixture(autouse=True)
def _isolamento(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                cache_isolado):
    """Zera o estado em módulo e isola o XDG_STATE_HOME em tmp_path."""
    mod._ESTADO_ATIVO = None
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    yield
    mod._ESTADO_ATIVO = None


def _arquivo_estado() -> Path:
    return mod.pasta_ativos() / f"{os.getpid()}.json"


def _ler_estado() -> dict:
    return json.loads(_arquivo_estado().read_text(encoding="utf-8"))


def _pid_morto() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_pasta_ativos_xdg_home_e_vazio(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert mod.pasta_ativos() == tmp_path / "git-revisor" / "ativos"
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setattr(mod.Path, "home", lambda: tmp_path)
    esperado = tmp_path / ".local/state/git-revisor/ativos"
    assert mod.pasta_ativos() == esperado
    monkeypatch.setenv("XDG_STATE_HOME", "")
    assert mod.pasta_ativos() == esperado


def test_iniciar_estado_grava_campos_iniciais(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod.time, "time", lambda: 1000.5)
    mod.iniciar_estado("revisar", "a" * 40)
    dados = _ler_estado()
    assert dados["schema"] == 1
    assert dados["pid"] == os.getpid()
    assert dados["acao"] == "revisar"
    assert dados["sha"] == "a" * 40
    assert dados["fase"] == "iniciando"
    assert dados["detalhe"] is None
    assert dados["parte"] is None
    assert dados["partes"] is None
    assert dados["modelo"] is None
    assert dados["inicio"] == dados["atualizado"] == 1000.5
    assert _arquivo_estado().read_text(encoding="utf-8").endswith("\n")


def test_permissoes_arquivo_e_pasta() -> None:
    pasta = mod.pasta_ativos()
    pasta.mkdir(parents=True)
    os.chmod(pasta, 0o755)
    mod.iniciar_estado("revisar", "a" * 40)
    assert stat.S_IMODE(pasta.stat().st_mode) == 0o700
    assert stat.S_IMODE(_arquivo_estado().stat().st_mode) == 0o600


def test_publicar_fase_nao_deixa_temporario() -> None:
    mod.iniciar_estado("revisar", "a" * 40)
    mod.publicar_fase("checks")
    assert _arquivo_estado().exists()
    assert list(mod.pasta_ativos().glob(".tmp-*")) == []


def test_publicar_fase_detalhe_fase_e_limite(
        monkeypatch: pytest.MonkeyPatch) -> None:
    agora = [1000.0]
    monkeypatch.setattr(mod.time, "time", lambda: agora[0])
    mod.iniciar_estado("revisar", "a" * 40)
    mod.publicar_fase("checks", detalhe="x" * 200)
    assert _ler_estado()["detalhe"] == "x" * 80
    mod.publicar_fase("checks", detalhe=7)
    dados = _ler_estado()
    assert dados["detalhe"] == 7
    assert dados["fase"] == "checks"
    antes = dados["atualizado"]
    agora[0] = 1001.0
    mod.publicar_fase()
    dados = _ler_estado()
    assert dados["fase"] == "checks"
    assert dados["atualizado"] == 1001.0
    assert dados["atualizado"] >= antes
    mod.publicar_fase(None, parte=2, partes=5)
    dados = _ler_estado()
    assert dados["parte"] == 2
    assert dados["partes"] == 5
    assert dados["fase"] == "checks"


def test_fase_atual_none_iniciando_e_push() -> None:
    assert mod.fase_atual() is None
    mod.iniciar_estado("revisar", "a" * 40)
    assert mod.fase_atual() == "iniciando"
    mod.publicar_fase("push")
    assert mod.fase_atual() == "push"


def test_symlink_em_ativos_nao_escreve_no_alvo(tmp_path: Path) -> None:
    alvo = tmp_path / "alvo"
    alvo.mkdir()
    pasta = mod.pasta_ativos()
    pasta.parent.mkdir(parents=True)
    pasta.symlink_to(alvo, target_is_directory=True)
    mod.iniciar_estado("revisar", "a" * 40)
    mod.publicar_fase("checks")
    assert list(alvo.iterdir()) == []


def test_symlink_no_pai_nao_escreve_no_alvo(tmp_path: Path) -> None:
    alvo = tmp_path / "alvo"
    alvo.mkdir()
    pai = tmp_path / "git-revisor"
    pai.symlink_to(alvo, target_is_directory=True)
    mod.iniciar_estado("revisar", "a" * 40)
    mod.publicar_fase("checks")
    assert list(alvo.iterdir()) == []


def test_falha_ao_gravar_nao_levanta_e_limpa_temporario(
        monkeypatch: pytest.MonkeyPatch) -> None:
    mod.iniciar_estado("revisar", "a" * 40)
    _arquivo_estado().unlink()

    def falhar_replace(*args, **kwargs):
        raise OSError("falha")

    monkeypatch.setattr(mod.os, "replace", falhar_replace)
    mod.publicar_fase("checks")
    assert not _arquivo_estado().exists()
    assert list(mod.pasta_ativos().glob(".tmp-*")) == []


def test_limpar_ativos_remove_so_pid_morto_json() -> None:
    pasta = mod.pasta_ativos()
    pasta.mkdir(parents=True)
    morto = _pid_morto()
    arq_morto = pasta / f"{morto}.json"
    arq_morto.write_text("{}", encoding="utf-8")
    invalido = pasta / "abc.json"
    invalido.write_text("{}", encoding="utf-8")
    txt = pasta / f"{morto}.txt"
    txt.write_text("{}", encoding="utf-8")
    atual = pasta / f"{os.getpid()}.json"
    atual.write_text("{}", encoding="utf-8")
    mod._limpar_ativos()
    assert not arq_morto.exists()
    assert invalido.exists()
    assert txt.exists()
    assert atual.exists()


def test_limpar_ativos_erros_de_kill_e_unlink(
        monkeypatch: pytest.MonkeyPatch) -> None:
    pasta = mod.pasta_ativos()
    pasta.mkdir(parents=True)
    arq = pasta / f"{_pid_morto()}.json"
    arq.write_text("{}", encoding="utf-8")

    def negar(*args, **kwargs):
        raise PermissionError("negado")

    monkeypatch.setattr(mod.os, "kill", negar)
    mod._limpar_ativos()
    assert arq.exists()

    def erro_generico(*args, **kwargs):
        raise OSError(5, "x")

    monkeypatch.setattr(mod.os, "kill", erro_generico)
    mod._limpar_ativos()
    assert arq.exists()

    def sumiu(*args, **kwargs):
        raise ProcessLookupError()

    def falhar_unlink(self, *args, **kwargs):
        raise OSError("falha unlink")

    monkeypatch.setattr(mod.os, "kill", sumiu)
    monkeypatch.setattr(mod.Path, "unlink", falhar_unlink)
    mod._limpar_ativos()
    assert arq.exists()


def test_limpar_ativos_limite_de_200(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pasta = mod.pasta_ativos()
    pasta.mkdir(parents=True)
    for numero in range(900001, 900204):
        (pasta / f"{numero}.json").write_text("{}", encoding="utf-8")

    def sumiu(*args, **kwargs):
        raise ProcessLookupError()

    monkeypatch.setattr(mod.os, "kill", sumiu)
    mod._limpar_ativos()
    restantes = sorted(arq.name for arq in pasta.glob("*.json"))
    assert restantes == ["900201.json", "900202.json", "900203.json"]

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "duzentos"))
    pasta2 = mod.pasta_ativos()
    pasta2.mkdir(parents=True)
    for numero in range(1, 201):
        (pasta2 / f"{numero}.json").write_text("{}", encoding="utf-8")
    mod._limpar_ativos()
    assert list(pasta2.glob("*.json")) == []


def test_nomes_nao_numericos_nao_contam_para_limite(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pasta = mod.pasta_ativos()
    pasta.mkdir(parents=True)
    for numero in range(900001, 900201):
        (pasta / f"{numero}.json").write_text("{}", encoding="utf-8")
    for indice in range(50):
        (pasta / f"x{indice}.json").write_text("{}", encoding="utf-8")

    def sumiu(*args, **kwargs):
        raise ProcessLookupError()

    monkeypatch.setattr(mod.os, "kill", sumiu)
    mod._limpar_ativos()
    restantes = sorted(arq.name for arq in pasta.glob("*.json"))
    assert restantes == sorted(f"x{i}.json" for i in range(50))

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "prefixo"))
    pasta2 = mod.pasta_ativos()
    pasta2.mkdir(parents=True)
    for indice in range(10):
        (pasta2 / f"0x{indice}.json").write_text("{}", encoding="utf-8")
    for numero in range(1, 201):
        (pasta2 / f"{numero}.json").write_text("{}", encoding="utf-8")
    mod._limpar_ativos()
    restantes2 = sorted(arq.name for arq in pasta2.glob("*.json"))
    assert restantes2 == sorted(f"0x{i}.json" for i in range(10))


def test_limpar_ativos_pasta_inexistente_arquivo_e_symlink(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "sem"))
    mod._limpar_ativos()

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "arquivo"))
    pasta = mod.pasta_ativos()
    pasta.parent.mkdir(parents=True)
    pasta.write_text("x", encoding="utf-8")
    mod._limpar_ativos()
    assert pasta.is_file()

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "link"))
    alvo = tmp_path / "alvo"
    alvo.mkdir()
    velho = alvo / f"{_pid_morto()}.json"
    velho.write_text("{}", encoding="utf-8")
    pasta_link = mod.pasta_ativos()
    pasta_link.parent.mkdir(parents=True)
    pasta_link.symlink_to(alvo, target_is_directory=True)
    mod._limpar_ativos()
    assert velho.exists()


def test_iniciar_estado_repo_e_git_dir(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    mod.iniciar_estado("revisar", "a" * 40)
    dados = _ler_estado()
    assert dados["repo"] is None
    assert dados["git_dir"] is None
    monkeypatch.setattr(mod, "toplevel", lambda: "/r")
    monkeypatch.setattr(mod, "git_comum", lambda: "/r/.git")
    mod.iniciar_estado("revisar", "a" * 40)
    dados = _ler_estado()
    assert dados["repo"] == "/r"
    assert dados["git_dir"] == "/r/.git"


def test_iniciar_estado_faz_faxina() -> None:
    pasta = mod.pasta_ativos()
    pasta.mkdir(parents=True)
    morto = pasta / f"{_pid_morto()}.json"
    morto.write_text("{}", encoding="utf-8")
    mod.iniciar_estado("revisar", "a" * 40)
    assert not morto.exists()
    assert _arquivo_estado().exists()


def test_encerrar_estado_sem_arquivo_pid_diferente_e_erro_unlink(
        monkeypatch: pytest.MonkeyPatch) -> None:
    mod.iniciar_estado("revisar", "a" * 40)
    assert _arquivo_estado().exists()
    mod.encerrar_estado()
    assert not _arquivo_estado().exists()
    assert mod.fase_atual() is None
    mod.encerrar_estado()

    _arquivo_estado().write_text("{}", encoding="utf-8")
    mod._ESTADO_ATIVO = {"pid": os.getpid() + 1, "fase": "x"}
    mod.encerrar_estado()
    assert _arquivo_estado().exists()
    assert mod._ESTADO_ATIVO is None

    mod._ESTADO_ATIVO = {"pid": os.getpid(), "fase": "x"}

    def falhar_unlink(self, *args, **kwargs):
        raise OSError("falha")

    monkeypatch.setattr(mod.Path, "unlink", falhar_unlink)
    mod.encerrar_estado()
    assert mod._ESTADO_ATIVO is None
    assert _arquivo_estado().exists()


def test_publicar_fase_grava_acentos_sem_escape() -> None:
    mod.iniciar_estado("revisar", "a" * 40)
    mod.publicar_fase("checks", detalhe="ação")
    texto = (mod.pasta_ativos() / f"{os.getpid()}.json").read_text(encoding="utf-8")
    assert "ação" in texto
