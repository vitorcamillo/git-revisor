"""Testes S1: revisão por IA segue a lista do painel (ordem.json)."""
from __future__ import annotations

import importlib.util
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "git_revisor", Path(__file__).parent.parent / "git_revisor.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

SAIDA_OK = "ok\n--- codex-ask: modo=review ---\nVEREDITO: APROVADO"
LISTA_USUARIO = {
    "correcao": ["codex", "claude", "glm", "muse"],
    "modelos": {"codex": {"modelo": "gpt-6.3-astra", "esforco": "medium"}},
}


def _escrever_ordem(dir_config: Path, dados: dict) -> None:
    pasta = dir_config / "git-revisor"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "ordem.json").write_text(json.dumps(dados), encoding="utf-8")


def _ambiente(tmp_path: Path, monkeypatch, ordem: dict | None = None) -> None:
    config = tmp_path / "config"
    estado = tmp_path / "estado"
    config.mkdir()
    estado.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_STATE_HOME", str(estado))
    monkeypatch.delenv("REVISOR_CMD_REVISAR", raising=False)
    monkeypatch.setattr(mod, "log", lambda msg: None)
    monkeypatch.setattr(mod.shutil, "which", lambda nome: f"/bin/{nome}")
    if ordem is not None:
        _escrever_ordem(config, ordem)


def _fake_chamadas(monkeypatch, handler):
    chamadas: list[dict] = []

    def fake(cmd, cwd, args, limite, stderr_out=None, env_extra=None):
        chamadas.append({"cmd": cmd, "cwd": cwd, "args": args,
                         "limite": limite, "env": env_extra,
                         "stderr_out": stderr_out})
        return handler(chamadas, cmd, args, stderr_out, env_extra)

    monkeypatch.setattr(mod, "chamar_comando", fake)
    return chamadas


def _sempre(codigo: int, saida: str = SAIDA_OK):
    def handler(chamadas, cmd, args, stderr_out, env_extra):
        return codigo, saida
    return handler


def test_lista_do_usuario_codex_aprova(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("APROVADO", SAIDA_OK)
    assert len(chamadas) == 1
    chamada = chamadas[0]
    assert chamada["cmd"] == ["codex-ask"]
    assert chamada["args"][:2] == ["--mode", "review"]
    env = chamada["env"]
    assert env["REVIEW_SOL_MODEL"] == "gpt-6.3-astra"
    assert env["REVIEW_EFFORT"] == "medium"
    assert env["REVIEW_FALLBACK_CHAIN"] == " "
    assert env["REVIEW_MUSE_DISABLE"] == "1"
    assert env["REVIEW_GLM_DISABLE"] == "1"


def test_codex_sem_cota_passa_para_claude(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    reset = int(time.time()) + 3600

    def handler(chamadas, cmd, args, stderr_out, env_extra):
        if len(chamadas) == 1:
            if stderr_out is not None:
                stderr_out.append(f"worker-ask-quota-reset: {reset}\n")
            return 75, ""
        return 0, SAIDA_OK

    chamadas = _fake_chamadas(monkeypatch, handler)
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("APROVADO", SAIDA_OK)
    assert len(chamadas) == 2
    assert chamadas[0]["cmd"] == ["codex-ask"]
    assert chamadas[1]["cmd"] == [
        "claude-ask", "--model", "claude-opus-5-5", "--effort", "high"]
    assert chamadas[1]["args"][:2] == ["--mode", "plan"]
    assert mod.sem_cota_ate("codex") == reset


def test_ordem_respeitada_glm_primeiro(tmp_path, monkeypatch) -> None:
    ordem = {"correcao": ["glm", "claude", "codex", "muse"]}
    _ambiente(tmp_path, monkeypatch, ordem)
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("APROVADO", SAIDA_OK)
    assert len(chamadas) == 1
    cmd = chamadas[0]["cmd"]
    assert cmd[0] == "zcode-worker"
    assert cmd[cmd.index("--model") + 1] == "GLM-5.4"
    assert cmd[cmd.index("--effort") + 1] == "max"
    assert chamadas[0]["args"][:3] == ["--mode", "plan", "--"]


def test_familia_sem_cota_e_pulada(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    mod.marcar_sem_cota("codex", int(time.time()) + 600)
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    assert mod.revisar_com_ia("prompt", str(tmp_path))[0] == "APROVADO"
    assert len(chamadas) == 1
    assert chamadas[0]["cmd"][0] == "claude-ask"


def test_wrapper_fora_do_path_e_pulado(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    monkeypatch.setattr(
        mod.shutil, "which",
        lambda nome: None if nome == "codex-ask" else f"/bin/{nome}")
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    assert mod.revisar_com_ia("prompt", str(tmp_path))[0] == "APROVADO"
    assert len(chamadas) == 1
    assert chamadas[0]["cmd"][0] == "claude-ask"


def test_erro_comum_para_sem_queimar_proxima(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    chamadas = _fake_chamadas(monkeypatch, _sempre(1, "falhou"))
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("ERRO", "falhou")
    assert len(chamadas) == 1


def test_todos_sem_cota_lista_esgotada(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    chamadas = _fake_chamadas(monkeypatch, _sempre(75, ""))
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("SEM_COTA", "")
    assert len(chamadas) == 4


def test_exit_124_passa_sem_marcar_cota(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)

    def handler(chamadas, cmd, args, stderr_out, env_extra):
        if len(chamadas) == 1:
            return 124, ""
        return 0, SAIDA_OK

    chamadas = _fake_chamadas(monkeypatch, handler)
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("APROVADO", SAIDA_OK)
    assert len(chamadas) == 2
    assert mod.sem_cota_ate("codex") is None


def test_sem_ordem_usa_ordem_historica(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch)
    assert mod.familias_revisao() == ("codex", "claude", "muse", "glm")
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    assert mod.revisar_com_ia("prompt", str(tmp_path))[0] == "APROVADO"
    assert len(chamadas) == 1
    assert chamadas[0]["cmd"] == ["codex-ask"]
    env = chamadas[0]["env"]
    assert "REVIEW_SOL_MODEL" not in env
    assert "REVIEW_EFFORT" not in env
    assert env["REVIEW_FALLBACK_CHAIN"] == " "
    assert env["REVIEW_MUSE_DISABLE"] == "1"
    assert env["REVIEW_GLM_DISABLE"] == "1"


def test_revisor_cmd_revisar_mantem_comando_unico(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    monkeypatch.setenv("REVISOR_CMD_REVISAR", "stub --x")
    chamadas = _fake_chamadas(monkeypatch, _sempre(75, ""))
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("SEM_COTA", "")
    assert len(chamadas) == 1
    assert chamadas[0]["cmd"] == ["stub", "--x"]
    assert chamadas[0]["args"][:2] == ["--mode", "review"]
    assert mod.sem_cota_ate("codex") is None


def test_sucesso_limpa_cota_vencida(tmp_path, monkeypatch) -> None:
    ordem = {"correcao": ["claude", "codex", "glm", "muse"]}
    _ambiente(tmp_path, monkeypatch, ordem)
    mod.marcar_sem_cota("claude", int(time.time()) - 10)
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    assert mod.revisar_com_ia("prompt", str(tmp_path))[0] == "APROVADO"
    assert len(chamadas) == 1
    assert chamadas[0]["cmd"][0] == "claude-ask"
    assert mod.sem_cota_ate("claude") is None


def test_cmd_modelos_mostra_revisao_da_lista(
        tmp_path, monkeypatch, capsys) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    assert mod.main(["modelos"]) == 0
    saida = json.loads(capsys.readouterr().out)
    assert saida["revisao"] == "segue a lista"
    assert saida["revisao_ordem"] == ["codex", "claude", "glm", "muse"]
    vazio = tmp_path / "vazio"
    vazio.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(vazio))
    assert mod.main(["modelos"]) == 0
    saida = json.loads(capsys.readouterr().out)
    assert saida["revisao"] == "codex-ask"


def test_exit_zero_sem_saida_e_erro_sem_descer(tmp_path, monkeypatch) -> None:
    """rc0 com saída vazia não é entrega (como no codex-ask): ERRO, 1 chamada."""
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, "  \n"))
    veredito, _ = mod.revisar_com_ia("prompt", str(tmp_path))
    assert veredito == "ERRO"
    assert len(chamadas) == 1


def test_prazo_total_esgotado_devolve_erro_sem_chamar(tmp_path, monkeypatch) -> None:
    """TEMPO_REVISOR vale para a lista inteira: sem prazo, nenhuma chamada."""
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    monkeypatch.setenv("REVISOR_TEMPO_REVISOR", "0")
    chamadas = _fake_chamadas(monkeypatch, _sempre(0))
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("ERRO", "")
    assert chamadas == []


def test_exit_zero_sem_veredito_e_inconclusivo(tmp_path, monkeypatch) -> None:
    """rc0 sem VEREDITO devolve INCONCLUSIVO com a mesma saída e uma chamada."""
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    saida = "texto sem veredito\n--- codex-ask: modo=review ---"
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, saida))
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == (
        "INCONCLUSIVO", saida)
    assert len(chamadas) == 1


def test_degrau_muse_e_glm_argv_exatos(tmp_path, monkeypatch) -> None:
    """degrau_revisao de muse e glm devolve argv e args exatos."""
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    monkeypatch.setattr(mod, "modelos_correcao", lambda: {
        "muse": ("muse-wonder-1.0", "max"), "glm": ("GLM-5.4", "max")})
    t = str(mod.TEMPO_DEGRAU_REVISAO)
    assert mod.degrau_revisao("muse") == (
        ["muse-ask", "--model", "muse-wonder-1.0", "--effort", "max",
         "--timeout", t], ["--mode", "plan"], {})
    assert mod.degrau_revisao("glm") == (
        ["zcode-worker", "--model", "GLM-5.4", "--effort", "max",
         "--queue-timeout", "300", "--timeout", t],
        ["--mode", "plan", "--"], {})


def test_prazo_sem_cota_limites(monkeypatch) -> None:
    """prazo_sem_cota respeita o teto; reset ausente/passado/não futuro usa o padrão."""
    monkeypatch.setattr(mod.time, "time", lambda: 1000.0)
    maximo = mod.COTA_ESPERA_MAX_S
    padrao = mod.COTA_ESPERA_PADRAO_S
    casos = [
        (None, 1000 + padrao),
        (1000, 1000 + padrao),
        (1001, 1001),
        (1000 + maximo, 1000 + maximo),
        (1000 + maximo + 1, 1000 + padrao),
    ]
    for reset, esperado in casos:
        monkeypatch.setattr(mod, "reset_de_cota",
                            lambda *a, r=reset, **k: r)
        assert mod.prazo_sem_cota("x") == esperado


def test_plano_encerrado_pula_a_familia_e_guarda_o_motivo(tmp_path, monkeypatch) -> None:
    """Wrapper sem plano: a lista segue, a próxima revisão nem chama e o motivo aparece."""
    _ambiente(tmp_path, monkeypatch, {"correcao": ["muse", "codex", "claude", "glm"]})
    logs: list[str] = []
    monkeypatch.setattr(mod, "log", logs.append)
    ate = int(time.time()) + 5 * 24 * 3600

    def handler(chamadas, cmd, args, stderr_out, env_extra):
        if cmd[0] != "muse-ask":
            return 0, SAIDA_OK
        stderr_out.append(f"worker-ask-quota-reset: {ate}\nworker-ask-blocked-reason: plano\n")
        return 75, ""
    chamadas = _fake_chamadas(monkeypatch, handler)
    for _ in range(2):
        assert mod.revisar_com_ia("p", str(tmp_path))[0] == "APROVADO"
    assert [c["cmd"][0] for c in chamadas] == ["muse-ask", "codex-ask", "codex-ask"]
    assert mod.sem_cota_ate("muse") == ate
    hora = time.strftime("%d/%m %H:%M", time.localtime(ate))
    assert f"revisor muse pulado: sem plano até {hora}" in logs
    mod.marcar_sem_cota("codex", ate)
    assert mod.motivo_sem_cota("codex") == "sem cota"
    mod.limpar_sem_cota("muse")
    assert "motivos" not in json.loads(mod.arquivo_cota_workers().read_text())
    mod.limpar_sem_cota("codex")
    assert not mod.arquivo_cota_workers().exists()
    assert mod.motivo_sem_cota("muse") == "sem cota"


def test_prazo_de_dois_segundos_ainda_chama(tmp_path, monkeypatch) -> None:
    """Prazo de 2 s ainda chama e trunca o limite para inteiro."""
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    monkeypatch.setenv("REVISOR_TEMPO_REVISOR", "2")
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    assert mod.revisar_com_ia("prompt", str(tmp_path)) == ("APROVADO", SAIDA_OK)
    assert len(chamadas) == 1
    assert chamadas[0]["limite"] == 1


def test_degrau_de_familia_desconhecida_levanta(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    monkeypatch.setattr(mod, "modelos_correcao",
                        lambda: {"xyz": ("m", "e")})
    try:
        mod.degrau_revisao("xyz")
    except KeyError:
        return
    raise AssertionError("família desconhecida deveria levantar KeyError")


def test_limpar_sem_cota_preserva_as_outras(tmp_path, monkeypatch) -> None:
    """Limpar uma família mantém o prazo das demais no arquivo."""
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    futuro = int(time.time()) + 600
    mod.marcar_sem_cota("codex", futuro)
    mod.marcar_sem_cota("claude", futuro)
    mod.limpar_sem_cota("codex")
    assert mod.sem_cota_ate("codex") is None
    assert mod.sem_cota_ate("claude") == futuro
    mod.limpar_sem_cota("claude")
    assert not mod.arquivo_cota_workers().exists()


def test_autorrevisao_quatro_familias(monkeypatch):
    monkeypatch.setattr(mod, "familia_worker_de", lambda sha: sha)
    for familia in ("codex", "claude", "muse", "glm"):
        assert mod.autorrevisao([familia], {familia})
        assert mod.autorrevisao([familia], {"desconhecido"})
        assert not mod.autorrevisao([familia], set(mod.REVISAO_ORDEM_PADRAO) - {familia})


def test_cotas_paralelas_preservam_outras_familias(tmp_path, monkeypatch):
    _ambiente(tmp_path, monkeypatch)
    familias = mod.REVISAO_ORDEM_PADRAO
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(mod.marcar_sem_cota, familias, range(1, 5)))
        assert list(map(mod.sem_cota_ate, familias)) == [1, 2, 3, 4]
        list(pool.map(mod.limpar_sem_cota, familias[:-1]))
    assert [mod.sem_cota_ate(f) for f in familias] == [None, None, None, 4]


def test_lista_pula_quem_fez_a_correcao_e_nao_vaza(tmp_path, monkeypatch) -> None:
    """Correção do codex: a revisão sai pelo Claude; a próxima volta ao codex."""
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    evitar = frozenset({"codex", "desconhecido"})
    assert mod.revisar_evitando(evitar, "p", str(tmp_path)) == ("APROVADO", SAIDA_OK)
    assert mod.revisar_com_ia("p", str(tmp_path)) == ("APROVADO", SAIDA_OK)
    assert [c["cmd"][0] for c in chamadas] == ["claude-ask", "codex-ask"]


def test_lista_toda_evitada_e_sem_cota(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch, LISTA_USUARIO)
    chamadas = _fake_chamadas(monkeypatch, _sempre(0, SAIDA_OK))
    evitar = frozenset(mod.REVISAO_ORDEM_PADRAO)
    assert mod.revisar_evitando(evitar, "p", str(tmp_path)) == ("SEM_COTA", "")
    assert chamadas == []


def test_marcar_sem_cota_cria_pastas_que_faltam(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "novo" / "estado"))
    mod.marcar_sem_cota("codex", 123)
    assert mod.sem_cota_ate("codex") == 123


def test_falha_ao_gravar_cota_nao_deixa_temporario(tmp_path, monkeypatch) -> None:
    _ambiente(tmp_path, monkeypatch)
    mod.marcar_sem_cota("codex", 1)

    def falha(*_args):
        raise OSError("disco cheio")
    monkeypatch.setattr(mod.os, "replace", falha)
    mod.marcar_sem_cota("claude", 2)
    pasta = mod.arquivo_cota_workers().parent
    assert sorted(p.name for p in pasta.iterdir()) == ["cota-workers.json",
                                                       "cota-workers.lock"]
    assert (mod.sem_cota_ate("codex"), mod.sem_cota_ate("claude")) == (1, None)
