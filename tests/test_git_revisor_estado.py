"""Testes Spec R1: publicação da fase dos processos ativos."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "git_revisor", Path(__file__).parent.parent / "git_revisor.py")
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Roda git no repositório temporário."""
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True)


@pytest.fixture(autouse=True)
def _zerar_estado():
    """Garante o estado de módulo zerado antes e depois de cada teste."""
    mod._ESTADO_ATIVO = None
    yield
    mod._ESTADO_ATIVO = None


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repositório git temporário isolado com o estado em tmp_path."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    caminho = tmp_path / "repo"
    caminho.mkdir()
    _git(caminho, "init", "-q")
    _git(caminho, "config", "user.email", "teste@exemplo.invalid")
    _git(caminho, "config", "user.name", "Teste")
    _git(caminho, "config", "revisor.enabled", "false")
    _git(caminho, "config", "revisor.cacheChecks", "false")
    monkeypatch.chdir(caminho)
    return caminho


def _arquivo_estado() -> Path:
    return mod.pasta_ativos() / f"{os.getpid()}.json"


def _ler_estado() -> dict:
    return json.loads(_arquivo_estado().read_text(encoding="utf-8"))


def test_iniciar_estado_cria_arquivo(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    mod.iniciar_estado("revisar", "a" * 40)
    assert _arquivo_estado().exists()
    dados = _ler_estado()
    assert dados["schema"] == 1
    assert dados["acao"] == "revisar"
    assert dados["sha"] == "a" * 40
    assert dados["fase"] == "iniciando"
    assert dados["pid"] == os.getpid()


def test_publicar_fase_corta_detalhe_e_mantem_sha(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    mod.iniciar_estado("revisar", "b" * 40)
    mod.publicar_fase("checks", detalhe="x" * 200)
    dados = _ler_estado()
    assert dados["fase"] == "checks"
    assert dados["sha"] == "b" * 40
    assert dados["detalhe"] == "x" * 80


def test_publicar_fase_sem_iniciar_nao_cria_arquivo(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    mod.publicar_fase("checks", detalhe="x")
    assert not mod.pasta_ativos().exists()
    assert not (tmp_path / "git-revisor").exists()


def test_encerrar_estado_apaga_e_repete_sem_falhar(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    mod.iniciar_estado("revisar")
    arquivo = _arquivo_estado()
    assert arquivo.exists()
    mod.encerrar_estado()
    assert not arquivo.exists()
    mod.encerrar_estado()


def test_encerrar_estado_pid_diferente_nao_apaga(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    mod.iniciar_estado("revisar")
    arquivo = _arquivo_estado()
    assert mod._ESTADO_ATIVO is not None
    mod._ESTADO_ATIVO["pid"] = os.getpid() + 1
    mod.encerrar_estado()
    assert arquivo.exists()


def test_pasta_ativos_impossivel_nao_levanta(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    (tmp_path / "git-revisor").write_text("arquivo", encoding="utf-8")
    mod.iniciar_estado("revisar", "a" * 40)
    mod.publicar_fase("checks", detalhe="x")


def test_faxina_remove_pid_morto_e_ignora_nome_invalido(
        tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    pasta = mod.pasta_ativos()
    pasta.mkdir(parents=True, mode=0o700)
    morto = pasta / "999999999.json"
    morto.write_text("{}", encoding="utf-8")
    invalido = pasta / "abc.json"
    invalido.write_text("{}", encoding="utf-8")
    mod.iniciar_estado("revisar")
    assert not morto.exists()
    assert invalido.exists()


def test_revisar_com_ia_publica_revisando(repo, monkeypatch) -> None:
    mod.iniciar_estado("revisar", "c" * 40)
    lidas: list[dict] = []

    def fake(cmd, cwd, args, limite, **kw):
        lidas.append(_ler_estado())
        return 0, "VEREDITO: APROVADO"

    monkeypatch.setattr(mod.shutil, "which", lambda nome: f"/usr/bin/{nome}")
    monkeypatch.setattr(mod, "chamar_comando", fake)
    veredito, _saida = mod.revisar_com_ia("prompt de teste", str(repo))
    assert veredito == "APROVADO"
    assert lidas and lidas[0]["fase"] == "revisando"


def test_trava_publica_fila_e_restaura(repo, monkeypatch) -> None:
    mod.iniciar_estado("revisar", "d" * 40)
    mod.publicar_fase("checks", detalhe="cmd")
    vistas: list[str] = []

    def fake_flock(arq, oper):
        if oper & mod.fcntl.LOCK_EX:
            vistas.append(_ler_estado()["fase"])
        return None

    monkeypatch.setattr(mod.fcntl, "flock", fake_flock)
    with mod.trava(timeout_s=None) as ok:
        assert ok is True
        assert mod.fase_atual() == "checks"
    assert vistas == ["fila"]
    assert mod.fase_atual() == "checks"


def test_trava_com_arquivo_nao_muda_fase(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    mod.iniciar_estado("revisar")
    mod.publicar_fase("revisando")

    def fake_flock(*args, **kwargs):
        return None

    monkeypatch.setattr(mod.fcntl, "flock", fake_flock)
    with mod.trava(0, arquivo=tmp_path / "outro.lock") as ok:
        assert ok is True
        assert mod.fase_atual() == "revisando"
    assert mod.fase_atual() == "revisando"


def test_subcomandos_consulta_nao_criam_arquivo(repo, capsys) -> None:
    assert mod.main(["status"]) == 0
    assert mod.main(["modelos"]) == 0
    capsys.readouterr()
    pasta = mod.pasta_ativos()
    assert not pasta.exists()
    assert not _arquivo_estado().exists()


def test_main_publica_durante_despacho_e_encerra(repo, monkeypatch) -> None:
    vistas: list[bool] = []

    def fake_despachar(sub, args):
        arquivo = _arquivo_estado()
        vistas.append(arquivo.exists())
        dados = _ler_estado()
        assert dados["acao"] == "revisar"
        assert dados["sha"] == "e" * 40
        return 0

    monkeypatch.setattr(mod, "despachar", fake_despachar)
    assert mod.main(["revisar", "e" * 40]) == 0
    assert vistas == [True]
    assert not _arquivo_estado().exists()
    assert mod.fase_atual() is None

    def fake_systemexit(sub, args):
        assert _arquivo_estado().exists()
        raise SystemExit(143)

    monkeypatch.setattr(mod, "despachar", fake_systemexit)
    with pytest.raises(SystemExit) as exc:
        mod.main(["revisar", "e" * 40])
    assert exc.value.code == 143
    assert not _arquivo_estado().exists()
    assert mod.fase_atual() is None


def test_estado_nunca_contem_prompt(repo, monkeypatch) -> None:
    mod.iniciar_estado("revisar", "f" * 40)
    segredo = "PROMPT-SECRETO-9f8e7d6c5b4a"
    lidos: list[str] = []

    def fake(cmd, cwd, args, limite, **kw):
        lidos.append(_arquivo_estado().read_text(encoding="utf-8"))
        return 0, "VEREDITO: APROVADO"

    monkeypatch.setattr(mod.shutil, "which", lambda nome: f"/usr/bin/{nome}")
    monkeypatch.setattr(mod, "chamar_comando", fake)
    veredito, _saida = mod.revisar_com_ia(
        segredo + " diff confidencial", str(repo))
    assert veredito == "APROVADO"
    assert lidos and segredo not in lidos[0]
    assert "diff confidencial" not in lidos[0]
