"""Testes Spec B: modelos e esforços configuráveis na cadeia de correção."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "git_revisor", Path(__file__).parent.parent / "git_revisor.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

PADROES = {
    "glm": ("GLM-5.4", "max"),
    "muse": ("muse-wonder-1.0", "max"),
    "codex": (None, None),
    "claude": ("claude-opus-5-5", "high"),
}
COMANDOS_PADRAO = {
    "glm": "zcode-worker --model GLM-5.4 --effort max --timeout 1500",
    "muse": "muse-ask --model muse-wonder-1.0 --effort max --timeout 1500",
    "codex": "codex-ask",
    "claude": "claude-ask --model claude-opus-5-5 --effort high",
}


def _escrever_config(tmp_path: Path, dados: object) -> None:
    pasta = tmp_path / "git-revisor"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "ordem.json").write_text(json.dumps(dados), encoding="utf-8")


def test_sem_arquivo_preserva_comandos_padrao(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert mod.modelos_correcao() == PADROES
    assert {f: mod.comando_correcao(f) for f in PADROES} == COMANDOS_PADRAO


def test_escolhas_validas_em_todas_as_familias(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": {
        "glm": {"modelo": "GLM-5.4", "esforco": "high"},
        "muse": {"modelo": "muse-next", "esforco": "medium"},
        "codex": {"modelo": "codex-v2", "esforco": "xhigh"},
        "claude": {"modelo": "claude-sonnet-5-5", "esforco": "medium"},
    }})
    assert mod.modelos_correcao() == {
        "glm": ("GLM-5.4", "high"), "muse": ("muse-next", "medium"),
        "codex": ("codex-v2", "xhigh"),
        "claude": ("claude-sonnet-5-5", "medium"),
    }
    assert mod.comando_correcao("codex") == "codex-ask --model codex-v2 --effort xhigh"
    assert mod.comando_correcao("claude") == "claude-ask --model claude-sonnet-5-5 --effort medium"


def test_modelo_sem_esforco_usa_padrao_da_familia(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": {
        "glm": {"modelo": "GLM-5.3"}, "codex": {"modelo": "codex-v2"}}})
    assert mod.modelos_correcao()["glm"] == ("GLM-5.3", "max")
    assert mod.modelos_correcao()["codex"] == ("codex-v2", None)


def test_esforco_incompativel_cai_no_padrao_da_familia(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": {
        "codex": {"modelo": "codex-v2", "esforco": "max"}}})
    assert mod.modelos_correcao()["codex"] == PADROES["codex"]
    assert mod.comando_correcao("codex") == "codex-ask"


def test_modelo_glm_nao_aceito_pelo_executor_cai_no_padrao(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": {
        "glm": {"modelo": "GLM-5.5", "esforco": "high"}}})
    assert mod.modelos_correcao()["glm"] == PADROES["glm"]
    assert mod.comando_correcao("glm") == COMANDOS_PADRAO["glm"]


@pytest.mark.parametrize("modelo", ["glm-5.4", "GLM-5.3-Flash", "glm-5.3", "FLASH"])
def test_glm_aceita_catalogo_canonico_sem_diferenciar_caixa(
        tmp_path, monkeypatch, modelo) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": {
        "glm": {"modelo": modelo, "esforco": "high"}}})
    assert mod.modelos_correcao()["glm"] == (modelo, "high")
    assert mod.comando_correcao("glm") == (
        f"zcode-worker --model {modelo} --effort high --timeout 1500")


def test_esforco_minimal_do_codex_cai_no_padrao(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": {
        "codex": {"modelo": "codex-v2", "esforco": "minimal"}}})
    assert mod.modelos_correcao()["codex"] == PADROES["codex"]
    assert mod.comando_correcao("codex") == "codex-ask"


def test_invalidos_sao_ignorados_individualmente(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    logs = []
    monkeypatch.setattr(mod, "log", logs.append)
    for valor in ["modelo com espaço", "x;y", "-modelo", "", 17]:
        _escrever_config(tmp_path, {"modelos": {
            "glm": {"modelo": valor},
            "claude": {"modelo": "claude-ok", "esforco": None},
        }})
        assert mod.modelos_correcao() == {
            "glm": PADROES["glm"], "muse": PADROES["muse"],
            "codex": PADROES["codex"], "claude": ("claude-ok", "high"),
        }
    modelos = {
        "glm": {"modelo": "GLM-5.3", "esforco": "high"},
        "muse": {"modelo": "muse-ok", "esforco": "impossível"},
        "codex": "não é dict",
        "claude": {"modelo": "claude-ok", "esforco": None},
        "desconhecida": {"modelo": "qualquer"},
    }
    _escrever_config(tmp_path, {"modelos": modelos})
    efetivos = mod.modelos_correcao()
    assert efetivos == {
        "glm": ("GLM-5.3", "high"), "muse": PADROES["muse"],
        "codex": PADROES["codex"], "claude": ("claude-ok", "high"),
    }
    assert any("modelo de muse inválido" in item for item in logs)
    assert any("modelo de codex inválido" in item for item in logs)


def test_modelos_lista_e_json_invalido_caem_nos_padroes(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": []})
    assert mod.modelos_correcao() == PADROES
    arquivo = tmp_path / "git-revisor" / "ordem.json"
    arquivo.write_text("{quebrado", encoding="utf-8")
    assert mod.modelos_correcao() == PADROES


def test_variavel_de_ambiente_vence_escolha(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "estado"))
    _escrever_config(tmp_path / "config", {"modelos": {
        "glm": {"modelo": "GLM-5.4", "esforco": "low"}}})
    monkeypatch.setenv("REVISOR_CMD_WORKER", "worker-custom --flag")
    monkeypatch.delenv("REVISOR_CMD_WORKER_MUSE", raising=False)
    monkeypatch.delenv("REVISOR_CMD_WORKER2", raising=False)
    monkeypatch.delenv("REVISOR_CMD_WORKER3", raising=False)
    chamados = []

    def fake(cmd, cwd, args, limite, stderr_out=None):
        chamados.append(cmd)
        return (0, "ok") if cmd[0] == "worker-custom" else (1, "falhou")

    monkeypatch.setattr(mod, "chamar_comando", fake)
    assert mod._rodar_cadeia("tarefa", str(tmp_path)) == "glm"
    assert chamados == [["worker-custom", "--flag"]]


def test_subcomando_modelos_imprime_json(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("REVISOR_CMD_REVISAR", "revisor-custom --arg")
    _escrever_config(tmp_path, {"modelos": {
        "glm": {"modelo": "GLM-5.4", "esforco": "high"}}})
    assert mod.main(["modelos"]) == 0
    resultado = json.loads(capsys.readouterr().out)
    assert resultado["schema"] == 1
    assert resultado["revisao"] == "revisor-custom"
    assert set(resultado["correcao"]) == set(PADROES)
    assert resultado["correcao"]["glm"] == {
        "modelo": "GLM-5.4", "esforco": "high",
        "padrao": {"modelo": "GLM-5.4", "esforco": "max"},
        "escolhido": True,
    }
    assert resultado["correcao"]["codex"]["escolhido"] is False


@pytest.mark.parametrize("familia,esforco", [
    ("glm", "minimal"), ("glm", "medium"), ("glm", "xhigh"), ("claude", "minimal"),
])
def test_esforco_que_o_executor_recusa_cai_no_padrao(tmp_path, monkeypatch, familia, esforco) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": {familia: {"modelo": "GLM-5.4" if familia == "glm" else "modelo-x", "esforco": esforco}}})
    assert mod.modelos_correcao()[familia] == PADROES[familia]


@pytest.mark.parametrize("esforco", ["low", "high", "max"])
def test_glm_aceita_os_esforcos_do_zcode_worker(tmp_path, monkeypatch, esforco) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    _escrever_config(tmp_path, {"modelos": {"glm": {"modelo": "GLM-5.4", "esforco": esforco}}})
    assert mod.modelos_correcao()["glm"] == ("GLM-5.4", esforco)
