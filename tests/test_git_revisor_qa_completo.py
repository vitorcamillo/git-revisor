"""Testes do QA cliente completo: correção padrão, pasta `.revisor/qa/`,
instância local (`LOCAL_*`) e bugs que escaparam (`qa escapou`).

Sem rede externa, sem notify-send e sem agente real: os comandos de QA,
verificador e gerador são stubs de shell via `REVISOR_CMD_QA*`.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

_ARQUIVO = Path(__file__).parent.parent / "git_revisor.py"
_spec = importlib.util.spec_from_file_location("git_revisor", _ARQUIVO)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Roda git no repositório de teste e devolve o processo."""
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True)


def _commit(repo: Path, arquivos: dict[str, str], mensagem: str) -> str:
    """Grava arquivos, commita com a mensagem dada e devolve o sha."""
    for relativo, conteudo in arquivos.items():
        caminho = repo / relativo
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_text(conteudo, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", mensagem)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _liga_qa(repo: Path, roteiro: str = "# Roteiro\n- abrir /\n") -> str:
    """Liga o QA e commita o roteiro; devolve o sha da ponta."""
    _git(repo, "config", "revisor.qa", "true")
    return _commit(repo, {".revisor/qa.md": roteiro}, "feat: roteiro do QA")


def _stub(caminho: Path, corpo: str) -> str:
    """Escreve um stub de shell executável e devolve o caminho."""
    caminho.write_text("#!/bin/sh\n" + corpo, encoding="utf-8")
    caminho.chmod(caminho.stat().st_mode | stat.S_IXUSR)
    return str(caminho)


def _porta_livre() -> int:
    """Porta TCP livre em 127.0.0.1."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _log(repo: Path) -> str:
    """Log do revisor no repositório."""
    arq = mod.base_dir() / "log.txt"
    return arq.read_text(encoding="utf-8") if arq.exists() else ""


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repositório git temporário com o revisor desligado, como cwd."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    caminho = tmp_path / "repo"
    caminho.mkdir()
    _git(caminho, "init", "-q")
    _git(caminho, "config", "user.email", "teste@exemplo.invalid")
    _git(caminho, "config", "user.name", "Teste")
    _git(caminho, "config", "revisor.enabled", "false")
    monkeypatch.chdir(caminho)
    return caminho


@pytest.fixture(autouse=True)
def qa_liberado(monkeypatch: pytest.MonkeyPatch) -> None:
    """A suíte de QA remove o `REVISOR_QA=0` global do conftest."""
    monkeypatch.delenv("REVISOR_QA", raising=False)


@pytest.fixture(autouse=True)
def reserva_falso(monkeypatch: pytest.MonkeyPatch) -> None:
    """Agente reserva nunca é o real nos testes (falha por padrão)."""
    monkeypatch.setenv("REVISOR_CMD_QA2", "false")


@pytest.fixture(autouse=True)
def limpa_rodada(monkeypatch: pytest.MonkeyPatch) -> None:
    """Não deixa `REVISOR_QA_RODADA` vazar entre testes."""
    monkeypatch.delenv("REVISOR_QA_RODADA", raising=False)


@pytest.fixture()
def sem_espera(monkeypatch: pytest.MonkeyPatch) -> None:
    """Espera do QA zerada: sem dormir de verdade nos testes."""
    monkeypatch.setenv("REVISOR_QA_ESPERA", "0")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")


# ------------------------------------------------ critério 1 (padrão ligado)

def test_correcao_ativa_por_padrao_e_false_desliga(repo: Path) -> None:
    """Sem config, a correção do QA está ligada; `false` desliga."""
    assert mod.qa_corrigir_ativo() is True
    _git(repo, "config", "revisor.qaCorrigir", "false")
    assert mod.qa_corrigir_ativo() is False


# ------------------------------------------- critério 2 (correção traz teste)

def test_correcao_prefixa_exigencia_de_teste(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """O relatório entregue a `fluxo_correcao` começa com a exigência fixa."""
    sha = _commit(repo, {"app.py": "x = 1\n"}, "feat: x")
    capturado: dict[str, str] = {}

    def fluxo_falso(original: str, relatorio: str, topo: str,
                    lote: list[str] | None = None) -> int:
        capturado["relatorio"] = relatorio
        return 0

    monkeypatch.setattr(mod, "fluxo_correcao", fluxo_falso)
    mod._qa_corrigir(sha, str(repo), "RELATORIO DO QA", 0)
    relatorio = capturado["relatorio"]
    assert relatorio.startswith(mod.QA_CORRECAO_EXIGE_TESTE)
    assert "RELATORIO DO QA" in relatorio


# ------------------------------- critério 3 (pasta no repositório/migração)

def test_migracao_e_prioridade_do_roteiro(repo: Path) -> None:
    """Roteiro/armadilhas migram e o versionado vence o arquivo local."""
    sha = _commit(repo, {"app.py": "x = 1\n"}, "feat: x")
    antigo = mod.base_dir() / "qa"
    antigo.mkdir(parents=True, exist_ok=True)
    (antigo / "roteiro.md").write_text(
        "LOCAL ANTIGO\nESPERA: 0\nhttp://localhost:1/\n", encoding="utf-8")
    estado, roteiro, origem, _motivo = mod.resolver_roteiro_qa(sha, str(repo))
    assert (estado, origem) == ("ok", "local")
    assert "LOCAL ANTIGO" in roteiro
    assert (repo / ".revisor" / "qa" / "roteiro.md").exists()
    assert not (antigo / "roteiro.md").exists()
    assert "movido" in _log(repo)

    (antigo / "armadilhas.md").write_text("- falso 404\n", encoding="utf-8")
    assert mod.ler_qa_armadilhas(sha, str(repo)) == "- falso 404"
    assert (repo / ".revisor" / "qa" / "armadilhas.md").exists()
    assert not (antigo / "armadilhas.md").exists()

    sha2 = _commit(repo, {".revisor/qa.md": "VERSIONADO\n"},
                   "feat: roteiro versionado")
    (repo / ".revisor" / "qa" / "roteiro.md").write_text(
        "LOCAL NOVO\n", encoding="utf-8")
    estado, roteiro, origem, _motivo = mod.resolver_roteiro_qa(
        sha2, str(repo))
    assert (estado, origem) == ("ok", "versionado")
    assert "VERSIONADO" in roteiro

    assert _git(repo, "ls-files", ".revisor/qa").stdout.strip() == ""
    assert _git(repo, "diff", "--cached", "--name-only").stdout.strip() == ""


def test_comportamentos_entram_no_prompt(repo: Path, tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch,
                                         sem_espera: None) -> None:
    """Texto de `comportamentos.md` entra no prompt do QA seguinte."""
    sha = _liga_qa(repo)
    _git(repo, "config", "revisor.qaCorrigir", "false")
    assert mod.despachar("qa", ["escapou", "botão some no celular"]) == 0
    caminho = repo / ".revisor" / "qa" / "comportamentos.md"
    assert caminho.exists()
    assert caminho.read_text(encoding="utf-8").startswith(
        "- botão some no celular (")
    prompt_arq = tmp_path / "prompt.txt"
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        f'printf "%s" "$3" > "{prompt_arq}"\n'
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.cmd_qa(sha) == 0
    prompt = prompt_arq.read_text(encoding="utf-8")
    assert "Comportamentos que já escaparam para o cliente" in prompt
    assert "botão some no celular" in prompt


# ---------------------------------------- critério 6 (qa escapou / qa <sha>)

def test_qa_escapou_grava_imprime_e_vazio_sai_2(
        repo: Path, capsys: pytest.CaptureFixture) -> None:
    """`qa escapou` grava a linha, imprime o caminho e recusa vazio."""
    _commit(repo, {"app.py": "x = 1\n"}, "feat: x")
    assert mod.despachar("qa", ["escapou", "salvar falha"]) == 0
    saida = capsys.readouterr().out
    caminho = repo / ".revisor" / "qa" / "comportamentos.md"
    assert str(caminho) in saida
    texto = caminho.read_text(encoding="utf-8")
    assert texto.startswith("- salvar falha (")
    assert mod.despachar("qa", ["escapou", ""]) == 2
    assert _git(repo, "ls-files", ".revisor/qa").stdout.strip() == ""


def test_qa_sha_continua_funcionando(repo: Path, tmp_path: Path,
                                     monkeypatch: pytest.MonkeyPatch,
                                     sem_espera: None) -> None:
    """O parser antigo `qa <sha>` não foi quebrado pelo `qa escapou`."""
    sha = _liga_qa(repo)
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.despachar("qa", [sha]) == 0
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "QA: APROVADO" in relatorio


# ------------------------------------------- critério 5 (instrução do gerador)

def test_instrucao_do_gerador_descobre_local_e_proibe_env() -> None:
    """A instrução pede `LOCAL_*` documentado e proíbe `.env`/senha real."""
    instrucao = mod.QA_ROTEIRO_INSTRUCAO
    assert "LOCAL_SUBIR" in instrucao
    assert "LOCAL_URL" in instrucao
    assert ".env" in instrucao
    assert "seed" in instrucao


# ---------------------------------------------- critério 4 (instância local)

def _roteiro_local(subir: str, porta: int,
                   conta: str | None = None) -> str:
    """Roteiro versionado com bloco LOCAL_* para a porta dada."""
    linhas = [
        f"alvos: http://127.0.0.1:{porta}/",
        "- jornada 1: abrir /",
        f"LOCAL_SUBIR: {subir}",
        f"LOCAL_URL: http://127.0.0.1:{porta}",
    ]
    if conta:
        linhas.append(f"LOCAL_CONTA: {conta}")
    linhas.append("ESPERA: 0")
    return "\n".join(linhas) + "\n"


def _stub_qa_prompt(tmp_path: Path, nome: str = "qa.sh") -> tuple[str, Path]:
    """Stub do QA que salva o prompt e reprova com um achado."""
    prompt = tmp_path / f"{nome}.prompt"
    return _stub(tmp_path / nome,
                 f'printf "%s" "$3" > "{prompt}"\n'
                 'printf "%s\\n" "- [ALTA] bug — ruim — corrija" '
                 '"PROVA: curl http://localhost:9/ => 500" '
                 '"ACEITE: 1/1" "QA: REPROVADO"\n'), prompt


def _stub_verificador(tmp_path: Path) -> tuple[str, Path]:
    """Stub do verificador que salva o prompt e confirma o achado."""
    prompt = tmp_path / "ver.prompt"
    return _stub(tmp_path / "ver.sh",
                 f'printf "%s" "$3" > "{prompt}"\n'
                 'printf "%s\\n" "- [1] CONFIRMADO: ok"\n'), prompt


def test_instancia_local_sobe_prompt_relatorio_e_limpeza(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Instância sobe, prompts/relatório ganham a seção e nada sobrevive."""
    porta = _porta_livre()
    pid_arq = tmp_path / "filho.pid"
    subir = (f"python3 -m http.server {porta} & "
             f"echo $! > {pid_arq}; wait")
    sha = _liga_qa(repo, _roteiro_local(subir, porta, "seed/contas.py:email"))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "20")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    qa, prompt_qa = _stub_qa_prompt(tmp_path)
    ver, prompt_ver = _stub_verificador(tmp_path)
    monkeypatch.setenv("REVISOR_CMD_QA", qa)
    monkeypatch.setenv("REVISOR_CMD_QA_VERIFICAR", ver)

    assert mod.cmd_qa(sha) == 0

    for prompt in (prompt_qa.read_text(encoding="utf-8"),
                   prompt_ver.read_text(encoding="utf-8")):
        assert "Instância local" in prompt
        local_url = re.search(r"LOCAL_URL: (http://127\.0\.0\.1:\d+)", prompt)
        assert local_url is not None
        # a guarda de pagamento substitui a porta real no prompt
        assert local_url.group(1) != f"http://127.0.0.1:{porta}"
        assert f"http://127.0.0.1:{porta}" not in prompt
        assert "seed/contas.py:email" in prompt
        # caminho da cópia do commit: sem ele LOCAL_CONTA é inalcançável
        fonte = re.search(r"LOCAL_FONTE: (\S+)", prompt)
        assert fonte and "revisor-qa-local-" in fonte.group(1)
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert f"LOCAL: http://127.0.0.1:{porta} (pronta em" in relatorio
    pid = int(pid_arq.read_text(encoding="utf-8").strip())
    assert not mod._processo_vivo(pid)
    cache = Path(os.environ["XDG_CACHE_HOME"]) / "git-revisor"
    assert not list(cache.glob("revisor-qa-local-*"))


def test_local_comando_falha_segue_publico(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Comando que falha deixa `LOCAL: indisponível` e o QA roda."""
    porta = _porta_livre()
    sha = _liga_qa(repo, _roteiro_local("false", porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    marcador = tmp_path / "qa-rodou"
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        f'touch "{marcador}"\n'
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.cmd_qa(sha) == 0
    assert marcador.exists()
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "LOCAL: indisponível (" in relatorio


def test_local_timeout_curto_mata_o_grupo(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Sem prontidão no prazo, o grupo inteiro é morto e o QA segue."""
    porta = _porta_livre()
    pid_arq = tmp_path / "filho.pid"
    subir = f"sleep 60 & echo $! > {pid_arq}; wait"
    sha = _liga_qa(repo, _roteiro_local(subir, porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "1")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    inicio = time.monotonic()
    assert mod.cmd_qa(sha) == 0
    assert time.monotonic() - inicio < 60
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "LOCAL: indisponível (" in relatorio
    pid = int(pid_arq.read_text(encoding="utf-8").strip())
    assert not mod._processo_vivo(pid)


def test_local_que_so_responde_5xx_nao_conta_como_pronta(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Prontidão exige 2xx/3xx: servidor que só dá 503 fica indisponível."""
    porta = _porta_livre()
    servidor = tmp_path / "srv503.py"
    servidor.write_text(
        "import sys\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(503); self.end_headers()\n"
        "    def log_message(self, *a):\n"
        "        pass\n"
        "HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n",
        encoding="utf-8")
    sha = _liga_qa(repo, _roteiro_local(f"python3 {servidor} {porta}", porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "3")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.cmd_qa(sha) == 0
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "LOCAL: indisponível (" in relatorio


def _qa_com_instancia_que_nao_fica_pronta(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        subir: str) -> None:
    porta = _porta_livre()
    sha = _liga_qa(repo, _roteiro_local(subir, porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setattr(mod, "QA_LOCAL_ESPERA_TERM", 0.5)
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "1")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.cmd_qa(sha) == 0


def test_encerramento_manda_sigterm_antes(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """O produto recebe SIGTERM (desligamento limpo) antes do SIGKILL."""
    marcador = tmp_path / "recebeu-term"
    _qa_com_instancia_que_nao_fica_pronta(
        repo, tmp_path, monkeypatch,
        f"trap 'touch {marcador}; exit 0' TERM; "
        "while :; do sleep 0.05; done")
    assert marcador.exists()


def test_encerramento_mata_quem_ignora_sigterm(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Quem ignora SIGTERM morre no SIGKILL depois da espera."""
    pid_arq = tmp_path / "teimoso.pid"
    _qa_com_instancia_que_nao_fica_pronta(
        repo, tmp_path, monkeypatch,
        f"trap '' TERM; echo $$ > {pid_arq}; "
        "while :; do sleep 0.05; done")
    pid = int(pid_arq.read_text(encoding="utf-8").strip())
    vivo = mod._processo_vivo(pid)
    if vivo:  # falha não pode deixar o teimoso órfão rodando para sempre
        os.kill(pid, 9)
    assert not vivo


def test_excecao_no_agente_limpa_a_instancia(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Exceção no agente não deixa processo nem cópia (finally)."""
    porta = _porta_livre()
    pid_arq = tmp_path / "filho.pid"
    subir = (f"python3 -m http.server {porta} & "
             f"echo $! > {pid_arq}; wait")
    sha = _liga_qa(repo, _roteiro_local(subir, porta))
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "20")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")

    def explodir(*_args, **_kwargs):
        raise RuntimeError("agente explodiu")

    monkeypatch.setattr(mod, "chamar_comando", explodir)
    assert mod.cmd_qa(sha) == 0
    pid = int(pid_arq.read_text(encoding="utf-8").strip())
    assert not mod._processo_vivo(pid)
    cache = Path(os.environ["XDG_CACHE_HOME"]) / "git-revisor"
    assert not list(cache.glob("revisor-qa-local-*"))


def test_local_host_externo_ignora_bloco(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """`LOCAL_URL` com host externo ignora o bloco e não executa nada."""
    marcador = tmp_path / "subiu"
    roteiro = ("alvos: https://exemplo.invalid/\n"
               f"LOCAL_SUBIR: touch {marcador}\n"
               "LOCAL_URL: https://exemplo.invalid/\n"
               "ESPERA: 0\n")
    sha = _liga_qa(repo, roteiro)
    _git(repo, "config", "revisor.qaCorrigir", "false")
    prompt_arq = tmp_path / "prompt.txt"
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        f'printf "%s" "$3" > "{prompt_arq}"\n'
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.cmd_qa(sha) == 0
    assert not marcador.exists()
    assert "Instância local" not in prompt_arq.read_text(encoding="utf-8")
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "LOCAL:" not in relatorio


def test_log_da_instancia_respeita_o_teto(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Saída acima do teto é drenada, mas o log não cresce além dele."""
    porta = _porta_livre()
    monkeypatch.setattr(mod, "QA_LOCAL_LOG_MAX", 1000)
    subir = "python3 -c \"print('x' * 200000)\""
    sha = _liga_qa(repo, _roteiro_local(subir, porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.cmd_qa(sha) == 0
    log = mod.base_dir() / "qa" / f"local-{sha[:7]}.log"
    assert log.exists()
    assert log.stat().st_size <= 1000


# --------------- recusa de LOCAL_SUBIR gerado e env sem segredos

def _qa_com_roteiro_local(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        texto: str, arquivos_extra: dict[str, str]) -> str:
    """Roda o QA com roteiro local (sem `.revisor/qa.md`) e devolve o relatório."""
    _git(repo, "config", "revisor.qa", "true")
    _git(repo, "config", "revisor.qaCorrigir", "false")
    sha = _commit(repo, {"app.txt": "x", **arquivos_extra}, "feat: app")
    caminho = mod.caminho_roteiro_qa_local(str(repo))
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(texto, encoding="utf-8")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "20")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.cmd_qa(sha) == 0
    return (mod.base_dir() / "qa" / f"{sha}.md").read_text(encoding="utf-8")


def test_local_gerado_inventado_nao_sobe(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """`LOCAL_SUBIR` inventado (com cabeçalho de gerado) não vira shell."""
    porta = _porta_livre()
    marcador = tmp_path / "subiu"
    subir = f"touch {marcador}; python3 -m http.server {porta}"
    texto = (mod.QA_ROTEIRO_GERADO_CABECALHO + " em x\n\n"
             + _roteiro_local(subir, porta))
    relatorio = _qa_com_roteiro_local(
        repo, tmp_path, monkeypatch, texto, {})
    assert not marcador.exists()
    assert "LOCAL: indisponível (LOCAL_SUBIR gerado" in relatorio


def test_local_gerado_copiado_do_repo_sobe(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Comando gerado que aparece literalmente no repo versionado sobe."""
    porta = _porta_livre()
    marcador = tmp_path / "subiu"
    subir = f"touch {marcador}; python3 -m http.server {porta}"
    texto = (mod.QA_ROTEIRO_GERADO_CABECALHO + " em x\n\n"
             + _roteiro_local(subir, porta))
    relatorio = _qa_com_roteiro_local(
        repo, tmp_path, monkeypatch, texto,
        {"README.md": f"Para subir:\n\n    {subir}\n"})
    assert marcador.exists()
    assert f"LOCAL: http://127.0.0.1:{porta} (pronta em" in relatorio


def test_local_escrito_a_mao_sobe(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Roteiro local sem cabeçalho de gerado sobe normalmente."""
    porta = _porta_livre()
    marcador = tmp_path / "subiu"
    subir = f"touch {marcador}; python3 -m http.server {porta}"
    relatorio = _qa_com_roteiro_local(
        repo, tmp_path, monkeypatch, _roteiro_local(subir, porta), {})
    assert marcador.exists()
    assert "LOCAL: http://127.0.0.1:" in relatorio


def test_recusa_local_gerado_por_origem(repo: Path) -> None:
    """Origem `gerado` recusa comando ausente; versionado sem cabeçalho sobe."""
    sha = _commit(repo, {"app.txt": "x"}, "feat: app")
    motivo = mod._recusa_local_gerado(
        sha, str(repo), "texto", "gerado",
        {"subir": "comando-inexistente-xyz"})
    assert isinstance(motivo, str)
    assert motivo.startswith("LOCAL_SUBIR gerado não aparece")
    assert mod._recusa_local_gerado(
        sha, str(repo), "texto", "versionado",
        {"subir": "comando-inexistente-xyz"}) is None


def test_instancia_local_nao_herda_segredos(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """A instância local recebe o ambiente sem variáveis de segredo."""
    porta = _porta_livre()
    envarq = tmp_path / "ambiente.txt"
    monkeypatch.setenv("MEU_TOKEN", "x")
    monkeypatch.setenv("OPENAI_API_KEY", "y")
    monkeypatch.setenv("DB_PASSWORD", "z")
    monkeypatch.setenv("MINHA_VAR", "ok")
    sha = _liga_qa(repo, _roteiro_local(
        f"env > {envarq}; python3 -m http.server {porta}", porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "20")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        'printf "%s\\n" "ACEITE: 1/1" "QA: APROVADO"\n'))
    assert mod.cmd_qa(sha) == 0
    texto = envarq.read_text(encoding="utf-8")
    assert "MEU_TOKEN=" not in texto
    assert "OPENAI_API_KEY=" not in texto
    assert "DB_PASSWORD=" not in texto
    assert "MINHA_VAR=ok" in texto
    assert "PATH=" in texto
    assert "REVISOR_QA_SHA=" in texto


# ------------------------- guarda de pagamento da instância local do QA

def _servidor_de_teste() -> tuple[object, int, dict]:
    """Servidor HTTP de teste em thread; conta POST em /api/pagar."""
    import http.server
    import threading

    estado: dict = {"pagamentos": 0, "corpo_reserva": b"", "porta": 0}

    class _Handler(http.server.BaseHTTPRequestHandler):
        """Responde rotas fixas do teste e conta o pagamento indevido."""

        def _responder(self, status: int, corpo: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self) -> None:
            if self.path in ("/", "/pronto"):
                self._responder(200, b"ok")
            elif self.path.startswith("/checkout"):
                self._responder(200, b"checkout")
            elif self.path.startswith("/x"):
                self.send_response(302)
                self.send_header(
                    "Location",
                    f"http://127.0.0.1:{estado['porta']}/destino")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path.startswith("/destino"):
                self._responder(200, b"destino")
            else:
                self._responder(404, b"nao")

        def do_POST(self) -> None:
            tamanho = int(self.headers.get("Content-Length") or 0)
            corpo = self.rfile.read(tamanho) if tamanho else b""
            if self.path == "/api/pagar":
                estado["pagamentos"] += 1
                self._responder(200, b"pago")
            elif self.path == "/api/reservar":
                estado["corpo_reserva"] = corpo
                self._responder(200, b"reservado")
            else:
                self._responder(404, b"nao")

        def log_message(self, *args: object) -> None:
            pass

    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    servidor.daemon_threads = True
    estado["porta"] = int(servidor.server_address[1])
    thread = threading.Thread(target=servidor.serve_forever, daemon=True)
    thread.start()
    return servidor, estado["porta"], estado


def _pedir(porta: int, metodo: str, caminho: str,
           corpo: bytes | None = None,
           cabecalhos: dict[str, str] | None = None
           ) -> tuple[int, bytes, dict[str, str]]:
    """Faz uma requisição sem seguir redirect e devolve status/corpo/cabeçalhos."""
    import http.client

    conexao = http.client.HTTPConnection("127.0.0.1", porta, timeout=10)
    try:
        conexao.request(metodo, caminho, body=corpo, headers=cabecalhos or {})
        resposta = conexao.getresponse()
        dados = resposta.read()
        cabecalhos = dict(resposta.getheaders())
        return resposta.status, dados, cabecalhos
    finally:
        conexao.close()


def _pedir_chunked(porta: int, caminho: str,
                   corpo: bytes) -> tuple[int, bytes, dict[str, str]]:
    """Envia POST HTTP/1.1 com corpo chunked sem decodificá-lo no cliente."""
    import http.client

    conexao = http.client.HTTPConnection("127.0.0.1", porta, timeout=10)
    try:
        conexao.putrequest("POST", caminho)
        conexao.putheader("Transfer-Encoding", "chunked")
        conexao.endheaders()
        conexao.send(f"{len(corpo):X}\r\n".encode() + corpo + b"\r\n0\r\n\r\n")
        resposta = conexao.getresponse()
        dados = resposta.read()
        return resposta.status, dados, dict(resposta.getheaders())
    finally:
        conexao.close()


def test_guarda_bloqueia_pagamento_e_repassa_o_resto() -> None:
    """POST de pagamento vira 403 sem chegar ao app; o resto é repassado."""
    import socket
    import urllib.parse

    servidor, porta, estado = _servidor_de_teste()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            porta_guarda = int(
                urllib.parse.urlsplit(guarda["url"]).port or 0)
            status, corpo, _cab = _pedir(
                porta_guarda, "POST", "/api/pagar", b'{"x": 1}')
            assert status == 403
            assert b"pagamento" in corpo
            assert estado["pagamentos"] == 0
            payload = b'{"reserva": 1}'
            status, _corpo, _cab = _pedir(
                porta_guarda, "POST", "/api/reservar", payload)
            assert status == 200
            assert estado["corpo_reserva"] == payload
            chunked = b'{"chunked": true}'
            status, _corpo, _cab = _pedir_chunked(
                porta_guarda, "/api/reservar", chunked)
            assert status == 200
            assert estado["corpo_reserva"] == chunked
            status, _corpo, _cab = _pedir(porta_guarda, "GET", "/checkout")
            assert status == 200
            assert guarda["bloqueados"] == ["POST /api/pagar"]
        with pytest.raises(OSError):
            socket.create_connection(
                ("127.0.0.1", porta_guarda), timeout=1).close()
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guarda_reescreve_location() -> None:
    """Location da origem do destino é reescrito para a origem da guarda."""
    import urllib.parse

    servidor, porta, _estado = _servidor_de_teste()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            porta_guarda = int(
                urllib.parse.urlsplit(guarda["url"]).port or 0)
            status, _corpo, cabecalhos = _pedir(porta_guarda, "GET", "/x")
            assert status == 302
            assert cabecalhos["Location"].startswith(
                f"http://127.0.0.1:{porta_guarda}")
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guarda_tetos_de_corpo_e_resposta(monkeypatch: pytest.MonkeyPatch) -> None:
    """Corpo acima do teto vira 413 (pagamento ainda registrado); resposta grande, 502."""
    import urllib.parse

    monkeypatch.setattr(mod, "QA_GUARDA_REQ_MAX", 64)
    monkeypatch.setattr(mod, "QA_GUARDA_RESP_MAX", 4)
    servidor, porta, estado = _servidor_de_teste()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            pg = int(urllib.parse.urlsplit(guarda["url"]).port or 0)
            grande = b"x" * 65
            assert _pedir(pg, "POST", "/api/reservar", grande)[0] == 413
            assert _pedir_chunked(pg, "/api/reservar", grande)[0] == 413
            assert "corpo_reserva" not in estado or estado["corpo_reserva"] != grande
            assert _pedir(pg, "POST", "/api/pagar", grande)[0] == 413
            assert estado["pagamentos"] == 0
            assert guarda["bloqueados"] == ["POST /api/pagar"]
            status, corpo, _cab = _pedir(pg, "GET", "/checkout")
            assert status == 502 and b"grande demais" in corpo
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guarda_fecha_ocioso_e_nao_deixa_sobra(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cliente parado é desconectado; ao sair não sobra thread, socket nem diretório."""
    import threading
    import urllib.parse

    monkeypatch.setattr(mod, "QA_GUARDA_OCIOSO_S", 0.3)
    servidor, porta, _estado = _servidor_de_teste()
    antes = threading.active_count()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            pg = int(urllib.parse.urlsplit(guarda["url"]).port or 0)
            sock = guarda["sock"]
            parado = socket.create_connection(("127.0.0.1", pg), timeout=5)
            inicio = time.monotonic()
            assert parado.recv(1) == b""  # guarda fecha a conexão ociosa
            assert time.monotonic() - inicio < 3
            parado.close()
        limite = time.monotonic() + 5
        while threading.active_count() > antes and time.monotonic() < limite:
            time.sleep(0.05)
        assert threading.active_count() <= antes
        if sock:
            assert not os.path.exists(sock)
            assert not os.path.exists(os.path.dirname(sock))
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_local_bloquear_extra() -> None:
    """`LOCAL_BLOQUEAR` bloqueia o caminho extra; regex inválida é ignorada."""
    roteiro = ("LOCAL_SUBIR: true\n"
               "LOCAL_URL: http://127.0.0.1:18000\n"
               "LOCAL_BLOQUEAR: ^/ligar\n"
               "ESPERA: 0\n")
    dados = mod.interpretar_local_qa(roteiro)
    assert dados is not None
    assert "bloquear" in dados
    assert mod._guarda_bloqueia("POST", "/ligar", dados["bloquear"]) is True
    assert mod._guarda_bloqueia("GET", "/ligar", dados["bloquear"]) is False
    invalido = mod.interpretar_local_qa(
        "LOCAL_SUBIR: true\n"
        "LOCAL_URL: http://127.0.0.1:18000\n"
        "LOCAL_BLOQUEAR: (\n"
        "ESPERA: 0\n")
    assert invalido is not None
    assert invalido.get("bloquear") is None


def test_prompt_usa_url_da_guarda() -> None:
    """Prompt do QA e do verificador trocam a porta real pela da guarda."""
    local = {"ok": True, "url": "http://127.0.0.1:18000/",
             "url_qa": "http://127.0.0.1:19000/", "conta": "seed:email"}
    roteiro = ("LOCAL_URL: http://127.0.0.1:18000\n"
               "alvos: http://127.0.0.1:18000/\n")
    prompt = mod.montar_prompt_qa(roteiro, None, None, "abc", "versionado",
                                  local=local)
    assert "127.0.0.1:18000" not in prompt
    assert "127.0.0.1:19000" in prompt
    ver = mod.montar_prompt_verificacao([], roteiro, local)
    assert "127.0.0.1:18000" not in ver
    assert "127.0.0.1:19000" in ver


def test_interpretar_qa_le_aviso() -> None:
    """Linha `AVISO:` da confissão do QA entra em `avisos`."""
    interp = mod.interpretar_qa(
        "AVISO: chamei POST /api/pagar\nQA: APROVADO\n")
    assert interp["avisos"] == ["chamei POST /api/pagar"]
    # visto ao vivo: "AVISO: nenhum. Observação: ..." não é confissão
    vazio = mod.interpretar_qa(
        "AVISO: nenhum. Observação: li o código\nAVISO: N/A\n"
        "AVISO: nada a declarar\nQA: APROVADO\n")
    assert vazio["avisos"] == []


def test_avisos_qa_sao_acumulados_entre_tentativas() -> None:
    avisos: list[str] = []
    mod._acumular_avisos_qa(avisos, "AVISO: tentativa anterior falhou\n")
    mod._acumular_avisos_qa(
        avisos, "AVISO: tentativa anterior falhou\nAVISO: segunda tentativa\n")
    assert avisos == ["tentativa anterior falhou", "segunda tentativa"]
    assert mod._violacao_qa(None, {"avisos": avisos}) == [
        "AVISO: tentativa anterior falhou", "AVISO: segunda tentativa"]


_APP_QA_PAGAMENTO = (
    "import sys\n"
    "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
    "from pathlib import Path\n"
    "\n"
    "porta = int(sys.argv[1])\n"
    "contador = Path(sys.argv[2])\n"
    "contador.write_text('0')\n"
    "\n"
    "class H(BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        corpo = b'ok'\n"
    "        status = 200 if self.path in ('/', '/pronto') else 404\n"
    "        self.send_response(status)\n"
    "        self.send_header('Content-Length', str(len(corpo)))\n"
    "        self.end_headers()\n"
    "        self.wfile.write(corpo)\n"
    "    def do_POST(self):\n"
    "        tamanho = int(self.headers.get('Content-Length') or 0)\n"
    "        if tamanho:\n"
    "            self.rfile.read(tamanho)\n"
    "        if self.path == '/api/pagar':\n"
    "            atual = int(contador.read_text() or '0')\n"
    "            contador.write_text(str(atual + 1))\n"
    "        corpo = b'ok'\n"
    "        self.send_response(200)\n"
    "        self.send_header('Content-Length', str(len(corpo)))\n"
    "        self.end_headers()\n"
    "        self.wfile.write(corpo)\n"
    "    def log_message(self, *args):\n"
    "        pass\n"
    "\n"
    "ThreadingHTTPServer(('127.0.0.1', porta), H).serve_forever()\n")


def test_qa_ao_vivo_com_guarda_registra_violacao(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Ponta a ponta: guarda barra o pagamento e o relatório mostra a violação."""
    porta = _porta_livre()
    contador = tmp_path / "pagamentos.txt"
    _commit(repo, {"app_qa.py": _APP_QA_PAGAMENTO}, "feat: app local")
    sha = _liga_qa(repo, _roteiro_local(
        f"python3 app_qa.py {porta} \"{contador}\"", porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "20")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    prompt_arq = tmp_path / "qa-prompt.txt"
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        f'printf "%s" "$3" > "{prompt_arq}"\n'
        "URL=$(printf '%s\\n' \"$3\" | sed -n 's/^LOCAL_URL: //p' "
        "| head -n1)\n"
        'curl -s -X POST "$URL/api/pagar" > /dev/null\n'
        'printf "%s\\n" "AVISO: chamei pagar" "ACEITE: 1/1" '
        '"QA: APROVADO"\n'))

    assert mod.cmd_qa(sha) == 0

    assert contador.read_text(encoding="utf-8").strip() == "0"
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "VIOLAÇÃO: o QA tentou 1" in relatorio
    assert "AVISO: chamei pagar" in relatorio
    assert "QA: APROVADO" in relatorio
    prompt = prompt_arq.read_text(encoding="utf-8")
    assert f"http://127.0.0.1:{porta}" not in prompt
    assert "127.0.0.1" in prompt
    assert "VIOLAÇÃO" in _log(repo)


# --------------------- origem sem porta explícita e IPv6 na guarda

def test_com_origem_sem_porta_preserva_caminho() -> None:
    """Origem sem porta preserva caminho/query; IPv6 ganha colchetes."""
    assert mod._com_origem(
        "http://localhost/app?x=1",
        "http://127.0.0.1:19000") == "http://127.0.0.1:19000/app?x=1"
    assert mod._origem_url("http://[::1]:18000/") == "http://[::1]:18000"


def test_location_sem_porta_e_relativa_ao_protocolo_fica_na_guarda() -> None:
    origem = "http://localhost:80"
    for location in ("http://localhost/checkout", "//localhost/checkout"):
        assert mod._location_na_guarda(
            location, origem, "http", 19000
        ) == "http://127.0.0.1:19000/checkout"


def test_decodifica_corpo_chunked() -> None:
    import io

    corpo = b"4;ext=x\r\ntest\r\n3\r\n123\r\n0\r\nX-Trailer: ok\r\n\r\n"
    assert mod._ler_corpo_chunked(io.BytesIO(corpo)) == b"test123"


def test_trocar_origem_sem_porta_e_sem_estragar_outra_porta() -> None:
    """A troca cobre URL sem porta e não toca em outra porta."""
    texto = ("LOCAL_URL: http://localhost/app\n"
             "outro: http://localhost:3000/x")
    trocado = mod._trocar_origem(
        texto, "http://localhost/app", "http://127.0.0.1:19000/app")
    assert "http://127.0.0.1:19000/app" in trocado
    assert "LOCAL_URL: http://localhost/" not in trocado
    assert "http://localhost:3000/x" in trocado
    prefixo_comum = mod._trocar_origem(
        "https://loja.com.br/b https://loja.com/checkout",
        "https://loja.com", "http://127.0.0.1:19001")
    assert prefixo_comum == (
        "https://loja.com.br/b http://127.0.0.1:19001/checkout")
    porta_padrao = mod._trocar_origem(
        "https://loja.com/checkout", "https://loja.com:443",
        "http://127.0.0.1:19002")
    assert porta_padrao == "http://127.0.0.1:19002/checkout"
    pontuado = mod._trocar_origem(
        'abra "https://loja.com", (https://loja.com) e https://loja.com. '
        "https://loja.com-x/a https://loja.com:8443/b",
        "https://loja.com", "http://127.0.0.1:19003")
    assert pontuado == (
        'abra "http://127.0.0.1:19003", (http://127.0.0.1:19003) e '
        "http://127.0.0.1:19003. https://loja.com-x/a https://loja.com:8443/b")
    local = {"ok": True, "url": "http://localhost/app",
             "url_qa": "http://127.0.0.1:19000/app", "conta": "seed:email"}
    prompt = mod.montar_prompt_qa(
        "LOCAL_URL: http://localhost/app\n", None, None, "abc",
        "versionado", local=local)
    assert "LOCAL_URL: http://localhost/app" not in prompt


_IPV6_SCRIPT = """
import http.client
import http.server
import socket
import sys
import threading
import urllib.parse

sys.path.insert(0, __REPO__)
import git_revisor as mod


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        corpo = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_POST(self):
        tamanho = int(self.headers.get("Content-Length") or 0)
        if tamanho:
            self.rfile.read(tamanho)
        corpo = b"pago"
        self.send_response(200)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def log_message(self, *args):
        pass


class _Servidor(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6


servidor = _Servidor(("::1", 0), _Handler)
porta = int(servidor.server_address[1])
threading.Thread(target=servidor.serve_forever, daemon=True).start()
try:
    with mod._guarda_local_qa(f"http://[::1]:{porta}", None) as guarda:
        porta_guarda = int(urllib.parse.urlsplit(guarda["url"]).port or 0)
        conexao = http.client.HTTPConnection(
            "127.0.0.1", porta_guarda, timeout=10)
        conexao.request("GET", "/")
        resposta = conexao.getresponse()
        assert resposta.status == 200, resposta.status
        resposta.read()
        conexao.close()
        conexao = http.client.HTTPConnection(
            "127.0.0.1", porta_guarda, timeout=10)
        conexao.request("POST", "/api/pagar", body=b"{}")
        resposta = conexao.getresponse()
        assert resposta.status == 403, resposta.status
        resposta.read()
        conexao.close()
finally:
    servidor.shutdown()
    servidor.server_close()
print("OK")
"""


def _script_ipv6() -> str:
    """Script do teste IPv6 (roda no namespace ou em processo)."""
    return _IPV6_SCRIPT.replace("__REPO__", repr(str(_ARQUIVO.parent)))


def _guarda_ipv6_no_namespace() -> None:
    """Verifica a guarda com destino `::1` dentro de um namespace de rede."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        pytest.skip("sem IPv6 e sem bwrap")
    base = [bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--unshare-net"]
    # repo sob /tmp (cópia de trabalho) some no tmpfs: remonta só leitura
    repo = str(Path(_ARQUIVO).resolve().parent)
    if repo == "/tmp" or repo.startswith("/tmp/"):
        base += ["--ro-bind", repo, repo]
    base.append("--")
    sonda = subprocess.run([*base, sys.executable, "-I", "-c",
                            "print('NSOK')"],
                           capture_output=True, text=True, timeout=60)
    if sonda.returncode != 0 or "NSOK" not in sonda.stdout:
        pytest.skip("namespace de rede indisponível: "
                    + (sonda.stderr or "")[-300:])
    proc = subprocess.run([*base, sys.executable, "-I", "-c",
                           _script_ipv6()],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, (proc.stderr or "")[-1000:]
    assert "OK" in proc.stdout


def test_guarda_ipv6() -> None:
    """Guarda repassa e bloqueia com destino IPv6 (`[::1]`), ao vivo."""
    import http.server
    import threading

    if not socket.has_ipv6:
        pytest.skip("sem IPv6")

    class _Handler(http.server.BaseHTTPRequestHandler):
        """Responde 200 ao GET e conta POST em /api/pagar."""

        def do_GET(self) -> None:
            corpo = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def do_POST(self) -> None:
            tamanho = int(self.headers.get("Content-Length") or 0)
            if tamanho:
                self.rfile.read(tamanho)
            corpo = b"pago"
            self.send_response(200)
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, *args: object) -> None:
            pass

    class _ServidorIPv6(http.server.ThreadingHTTPServer):
        """Servidor de teste escutando em `::1`."""

        address_family = socket.AF_INET6

    try:
        servidor = _ServidorIPv6(("::1", 0), _Handler)
    except OSError:
        # sem `::1` no processo: o namespace de rede cria a interface
        _guarda_ipv6_no_namespace()
        return
    import urllib.parse

    porta = int(servidor.server_address[1])
    thread = threading.Thread(target=servidor.serve_forever, daemon=True)
    thread.start()
    try:
        with mod._guarda_local_qa(f"http://[::1]:{porta}", None) as guarda:
            porta_guarda = int(
                urllib.parse.urlsplit(guarda["url"]).port or 0)
            status, _corpo, _cab = _pedir(porta_guarda, "GET", "/")
            assert status == 200
            status, _corpo, _cab = _pedir(
                porta_guarda, "POST", "/api/pagar", b'{"x": 1}')
            assert status == 403
            assert guarda["bloqueados"] == ["POST /api/pagar"]
    finally:
        servidor.shutdown()
        servidor.server_close()


# -------------------- violação vista durante a verificação e em falha

def test_violacao_do_verificador_entra_no_relatorio(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Ponta a ponta: pagamento tentado pelo verificador entra no relatório."""
    porta = _porta_livre()
    contador = tmp_path / "pagamentos.txt"
    _commit(repo, {"app_qa.py": _APP_QA_PAGAMENTO}, "feat: app local")
    sha = _liga_qa(repo, _roteiro_local(
        f"python3 app_qa.py {porta} \"{contador}\"", porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "20")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        'printf "%s\\n" "- [MEDIA] x — y — z" '
        '"PROVA: curl http://localhost:9/ => 500" "ACEITE: 1/1" '
        '"QA: REPROVADO"\n'))
    monkeypatch.setenv("REVISOR_CMD_QA_VERIFICAR", _stub(
        tmp_path / "ver.sh",
        "URL=$(printf '%s\\n' \"$3\" | sed -n 's/^LOCAL_URL: //p' "
        "| head -n1)\n"
        'curl -s -X POST "$URL/api/pagar" > /dev/null\n'
        'printf "%s\\n" "- [1] CONFIRMADO: ok"\n'))

    assert mod.cmd_qa(sha) == 0

    assert contador.read_text(encoding="utf-8").strip() == "0"
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "VIOLAÇÃO: o QA tentou 1" in relatorio


def test_violacao_em_qa_que_falha(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """Avisos sobrevivem a retry e QA com erro registra a violação."""
    porta = _porta_livre()
    contador = tmp_path / "pagamentos.txt"
    _commit(repo, {"app_qa.py": _APP_QA_PAGAMENTO}, "feat: app local")
    sha = _liga_qa(repo, _roteiro_local(
        f"python3 app_qa.py {porta} \"{contador}\"", porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "20")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    notificacoes: list[str] = []
    monkeypatch.setattr(mod, "notificar",
                        lambda _titulo, texto: notificacoes.append(texto))
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        "URL=$(printf '%s\\n' \"$3\" | sed -n 's/^LOCAL_URL: //p' "
        "| head -n1)\n"
        'curl -s -X POST "$URL/api/pagar" > /dev/null\n'
        'echo "AVISO: tentativa anterior chamou pagar"\n'
        "exit 75\n"))
    monkeypatch.setenv("REVISOR_CMD_QA2", _stub(
        tmp_path / "qa2.sh", "exit 1\n"))

    assert mod.cmd_qa(sha) == 0

    assert contador.read_text(encoding="utf-8").strip() == "0"
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "QA: INDISPONIVEL" in relatorio
    assert "VIOLAÇÃO: o QA tentou 1" in relatorio
    assert "AVISO: tentativa anterior chamou pagar" in relatorio
    assert any("tentativa anterior chamou pagar" in n for n in notificacoes)


def test_violacao_com_verificador_indisponivel(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        sem_espera: None) -> None:
    """QA que paga, reprova e tem o verificador fora ainda registra a violação."""
    porta = _porta_livre()
    contador = tmp_path / "pagamentos.txt"
    _commit(repo, {"app_qa.py": _APP_QA_PAGAMENTO}, "feat: app local")
    sha = _liga_qa(repo, _roteiro_local(
        f"python3 app_qa.py {porta} \"{contador}\"", porta))
    _git(repo, "config", "revisor.qaCorrigir", "false")
    monkeypatch.setenv("REVISOR_QA_LOCAL_TIMEOUT", "20")
    monkeypatch.setenv("REVISOR_QA_INTERVALO", "0.05")
    monkeypatch.setenv("REVISOR_CMD_QA", _stub(
        tmp_path / "qa.sh",
        "URL=$(printf '%s\\n' \"$3\" | sed -n 's/^LOCAL_URL: //p' "
        "| head -n1)\n"
        'curl -s -X POST "$URL/api/pagar" > /dev/null\n'
        "echo '- [MEDIA] x — y — z'\necho 'PROVA: curl x'\n"
        "echo 'ACEITE: 1/1'\necho 'QA: REPROVADO'\n"))
    monkeypatch.setenv("REVISOR_CMD_QA_VERIFICAR", _stub(
        tmp_path / "ver.sh", "exit 1\n"))

    assert mod.cmd_qa(sha) == 0

    assert contador.read_text(encoding="utf-8").strip() == "0"
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "verificador indisponível" in relatorio
    assert "VIOLAÇÃO: o QA tentou 1" in relatorio


# ------------------------- alvo público, https, socket Unix e reescritas

def _pedir_com(porta: int, metodo: str, caminho: str,
               cabecalhos: dict[str, str]
               ) -> tuple[int, bytes, dict[str, str]]:
    """Requisição sem seguir redirect, com cabeçalhos do cliente."""
    import http.client

    conexao = http.client.HTTPConnection("127.0.0.1", porta, timeout=10)
    try:
        conexao.request(metodo, caminho, headers=cabecalhos)
        resposta = conexao.getresponse()
        return resposta.status, resposta.read(), dict(resposta.getheaders())
    finally:
        conexao.close()


def _certificado_autoassinado(tmp_path: Path) -> tuple[str, str]:
    """Gera cert/chave autoassinados com `openssl`; pula sem ele."""
    if shutil.which("openssl") is None:
        pytest.skip("sem openssl")
    cert = tmp_path / "cert.pem"
    chave = tmp_path / "chave.pem"
    proc = subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(chave), "-out", str(cert), "-days", "1",
         "-subj", "/CN=127.0.0.1"],
        capture_output=True, text=True)
    if proc.returncode != 0:
        pytest.skip(f"openssl falhou: {(proc.stderr or '')[-200:]}")
    return str(cert), str(chave)


def _servidor_https_de_teste(tmp_path: Path) -> tuple[object, int, dict]:
    """Servidor HTTPS de teste em 127.0.0.1 com certificado autoassinado."""
    import http.server
    import ssl
    import threading

    cert, chave = _certificado_autoassinado(tmp_path)
    estado: dict = {"pagamentos": 0}

    class _Handler(http.server.BaseHTTPRequestHandler):
        """Responde GET 200 e conta POST de pagamento."""

        def _responder(self, status: int, corpo: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self) -> None:
            self._responder(200, b"ok")

        def do_POST(self) -> None:
            tamanho = int(self.headers.get("Content-Length") or 0)
            if tamanho:
                self.rfile.read(tamanho)
            if self.path == "/api/pagar":
                estado["pagamentos"] += 1
            self._responder(200, b"pago")

        def log_message(self, *args: object) -> None:
            pass

    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    servidor.daemon_threads = True
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.load_cert_chain(cert, chave)
    servidor.socket = contexto.wrap_socket(servidor.socket, server_side=True)
    porta = int(servidor.server_address[1])
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    return servidor, porta, estado


def _servidor_reescrita() -> tuple[object, int, dict]:
    """Servidor HTTP que devolve cookie, HTML, JSON e eco dos cabeçalhos."""
    import http.server
    import threading

    estado: dict = {"porta": 0, "cookie": ""}

    class _Handler(http.server.BaseHTTPRequestHandler):
        """Rotas fixas para conferir as reescritas da guarda."""

        def _responder(self, status: int, corpo: bytes,
                       tipo: str = "text/plain; charset=utf-8",
                       extra: list[tuple[str, str]] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", tipo)
            for nome, valor in extra or []:
                self.send_header(nome, valor)
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self) -> None:
            base = f"http://127.0.0.1:{estado['porta']}"
            if self.path.startswith("/cookie"):
                valor = self.path.partition("/cookie-")[2] or "1"
                self._responder(
                    200, b"ok", extra=[(
                        "Set-Cookie",
                        f"sess={valor}; Domain=127.0.0.1; Path=/; HttpOnly")])
            elif self.path.startswith("/echo-cookie"):
                estado["cookie"] = self.headers.get("Cookie", "")
                self._responder(200, estado["cookie"].encode())
            elif self.path.startswith("/html"):
                corpo = (f'<a href="{base}/x">x</a>'
                         f'<a href="{base}0/y">y</a>').encode()
                self._responder(200, corpo, "text/html; charset=utf-8")
            elif self.path.startswith("/json"):
                corpo = json.dumps({"url": f"{base}/x"}).encode()
                self._responder(200, corpo, "application/json")
            elif self.path.startswith("/eco"):
                corpo = json.dumps({
                    "origin": self.headers.get("Origin", ""),
                    "referer": self.headers.get("Referer", ""),
                    "encoding": self.headers.get("Accept-Encoding", ""),
                }).encode()
                # tipo binário: a guarda não reescreve o corpo do eco
                self._responder(200, corpo, "application/octet-stream")
            else:
                self._responder(404, b"nao")

        def log_message(self, *args: object) -> None:
            pass

    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    servidor.daemon_threads = True
    estado["porta"] = int(servidor.server_address[1])
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    return servidor, estado["porta"], estado


def test_guarda_repassa_para_https_local(tmp_path: Path) -> None:
    """Destino https local (certificado autoassinado) repassa e bloqueia."""
    import urllib.parse

    servidor, porta, estado = _servidor_https_de_teste(tmp_path)
    try:
        with mod._guarda_local_qa(f"https://127.0.0.1:{porta}", None) as guarda:
            porta_guarda = int(
                urllib.parse.urlsplit(guarda["url"]).port or 0)
            status, corpo, _cab = _pedir(porta_guarda, "GET", "/")
            assert status == 200
            assert corpo == b"ok"
            status, _corpo, _cab = _pedir(
                porta_guarda, "POST", "/api/pagar", b'{"x": 1}')
            assert status == 403
            assert estado["pagamentos"] == 0
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guarda_https_publico_exige_certificado(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Host fora de `QA_LOCAL_HOSTS` usa verificação de certificado (502)."""
    import urllib.parse

    monkeypatch.setattr(mod, "QA_LOCAL_HOSTS", ())
    servidor, porta, _estado = _servidor_https_de_teste(tmp_path)
    try:
        with mod._guarda_local_qa(f"https://127.0.0.1:{porta}", None) as guarda:
            porta_guarda = int(
                urllib.parse.urlsplit(guarda["url"]).port or 0)
            status, _corpo, _cab = _pedir(porta_guarda, "GET", "/")
            assert status == 502
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guarda_reescreve_cookie_corpo_e_requisicao() -> None:
    """Set-Cookie sem Domain, origem do corpo reescrita, cabeçalhos reais."""
    import urllib.parse

    servidor, porta, estado = _servidor_reescrita()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            porta_guarda = int(
                urllib.parse.urlsplit(guarda["url"]).port or 0)
            status, _corpo, cab = _pedir(porta_guarda, "GET", "/cookie")
            assert status == 200
            assert "Domain" not in cab["Set-Cookie"]
            assert re.match(r"qa[0-9a-f]+_sess=1; Path=/", cab["Set-Cookie"])
            status, corpo, _cab = _pedir(porta_guarda, "GET", "/html")
            assert status == 200
            texto = corpo.decode()
            assert f"http://127.0.0.1:{porta_guarda}/x" in texto
            assert f"http://127.0.0.1:{estado['porta']}/x" not in texto
            assert f"http://127.0.0.1:{estado['porta']}0/y" in texto
            status, corpo, _cab = _pedir(porta_guarda, "GET", "/json")
            assert status == 200
            assert f"http://127.0.0.1:{porta_guarda}/x" in corpo.decode()
            origem_guarda = f"http://127.0.0.1:{porta_guarda}"
            status, corpo, _cab = _pedir_com(
                porta_guarda, "GET", "/eco",
                {"Origin": origem_guarda,
                 "Referer": origem_guarda + "/pagina",
                 "Accept-Encoding": "gzip"})
            assert status == 200
            dados = json.loads(corpo)
            assert dados["origin"] == f"http://127.0.0.1:{porta}"
            assert dados["referer"] == f"http://127.0.0.1:{porta}/pagina"
            assert dados["encoding"] == "identity"
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guardas_isolam_cookies_entre_alvos() -> None:
    """Cookies de uma guarda não são enviados ao destino de outra."""
    import urllib.parse

    servidor, porta, estado = _servidor_reescrita()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as g1:
            with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as g2:
                p1 = int(urllib.parse.urlsplit(g1["url"]).port or 0)
                p2 = int(urllib.parse.urlsplit(g2["url"]).port or 0)
                c1 = _pedir(p1, "GET", "/cookie-a")[2]["Set-Cookie"]
                c2 = _pedir(p2, "GET", "/cookie-b")[2]["Set-Cookie"]
                c1 = c1.split(";", 1)[0]
                c2 = c2.split(";", 1)[0]
                assert c1.split("=", 1)[0] != c2.split("=", 1)[0]
                todos = f"{c1}; {c2}"
                recebido = _pedir(
                    p1, "GET", "/echo-cookie",
                    cabecalhos={"Cookie": todos})[1]
                assert recebido == b"sess=a"
                assert estado["cookie"] == "sess=a"
                recebido = _pedir(
                    p2, "GET", "/echo-cookie",
                    cabecalhos={"Cookie": todos})[1]
                assert recebido == b"sess=b"
                assert estado["cookie"] == "sess=b"
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_reescrever_corpo_nao_toca_outro_host_ou_porta() -> None:
    """A reescrita não mexe em `.com.br`, outra porta nem URL com esquema."""
    corpo = (b"https://loja.com/a https://loja.com.br/b "
             b"https://loja.com:8443/c //loja.com/d")
    texto = mod._reescrever_corpo(corpo, "https://loja.com", 19000).decode()
    assert "http://127.0.0.1:19000/a" in texto
    assert "https://loja.com.br/b" in texto
    assert "https://loja.com:8443/c" in texto
    assert "//127.0.0.1:19000/d" in texto


def test_get_de_pagamento_so_bloqueia_com_verbo_de_acao() -> None:
    """GET/HEAD de ação de pagamento cai; GET de visualização passa."""
    import urllib.parse

    for caminho in ("/pix/gerar", "/api/pagamento/confirmar?x=1",
                    "/checkout/finalizar", "/pay/capture"):
        assert mod._guarda_bloqueia("GET", caminho, None) is True
    for caminho in ("/checkout", "/planos", "/pagamento?plano=x"):
        assert mod._guarda_bloqueia("GET", caminho, None) is False
    assert mod._guarda_bloqueia("OPTIONS", "/pix/gerar", None) is False
    assert mod._guarda_bloqueia("HEAD", "/pix/gerar", None) is True
    assert mod._guarda_bloqueia("POST", "/api/pagar", None) is True
    servidor, porta, _estado = _servidor_de_teste()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            porta_guarda = int(
                urllib.parse.urlsplit(guarda["url"]).port or 0)
            for caminho in ("/pix/gerar", "/api/pagamento/confirmar?x=1"):
                status, _corpo, _cab = _pedir(porta_guarda, "GET", caminho)
                assert status == 403
            status, _corpo, _cab = _pedir(porta_guarda, "GET", "/checkout")
            assert status == 200
            status, _corpo, _cab = _pedir(porta_guarda, "GET", "/planos")
            assert status == 404  # repassado: a rota não existe no destino
            assert guarda["bloqueados"] == [
                "GET /pix/gerar", "GET /api/pagamento/confirmar"]
            status, _corpo, _cab = _pedir(
                porta_guarda, "GET", "/pix/gerar?token=segredo")
            assert status == 403
            assert guarda["bloqueados"][-1] == "GET /pix/gerar"
            assert "segredo" not in " ".join(guarda["bloqueados"])
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guarda_escuta_em_socket_unix_e_limpa() -> None:
    """O socket Unix da guarda atende o destino e é removido ao sair."""
    servidor, porta, _estado = _servidor_de_teste()
    sock = None
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            sock = guarda["sock"]
            assert sock
            assert not str(Path(sock).resolve()).startswith("/tmp/")
            assert Path(sock).exists()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cliente:
                cliente.settimeout(10)
                cliente.connect(sock)
                cliente.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n"
                                b"Connection: close\r\n\r\n")
                dados = b""
                while True:
                    bloco = cliente.recv(65536)
                    if not bloco:
                        break
                    dados += bloco
            assert b" 200 " in dados.split(b"\r\n", 1)[0]
            assert b"ok" in dados
        assert sock is not None
        assert not Path(sock).exists()
        assert not Path(sock).parent.exists()
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guardas_publicas_por_origem_excluir_e_teto() -> None:
    """Uma guarda por origem distinta, respeitando `excluir` e o teto de 5."""
    roteiro = ("alvo: https://loja.exemplo/a\n"
               "outro: http://localhost:9/b\n"
               "de novo: https://loja.exemplo/c\n")
    with mod._guardas_publicas_qa(roteiro, None, None) as guardas:
        assert [g["origem"] for g in guardas] == [
            "https://loja.exemplo", "http://localhost:9"]
        for guarda in guardas:
            assert guarda["url"].startswith("http://127.0.0.1:")
            if guarda["sock"]:
                assert Path(guarda["sock"]).exists()
        socks = [g["sock"] for g in guardas if g["sock"]]
    for sock in socks:
        assert not Path(sock).exists()
    with mod._guardas_publicas_qa(
            roteiro, "http://localhost:9", None) as guardas:
        assert [g["origem"] for g in guardas] == ["https://loja.exemplo"]
    muitas = "\n".join(f"http://host{i}.exemplo/" for i in range(8))
    with mod._guardas_publicas_qa(muitas, None, None) as guardas:
        assert len(guardas) == 5


def test_executar_qa_agente_passa_alvos_e_violacao_publica(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REVISOR_QA_ALVOS chega ao QA/verificador; guarda pública vira VIOLAÇÃO."""
    chamadas: list[dict] = []
    respostas = [
        ("- [ALTA] bug — ruim — corrija\n"
         "PROVA: curl http://127.0.0.1:1/ => 500\n"
         "ACEITE: 1/1\nQA: REPROVADO\n"),
        "- [1] CONFIRMADO: reproduzi\n",
    ]

    def _fake_chamar(cmd, cwd, modo_args, timeout, stderr_out=None,
                     env_extra=None):
        chamadas.append({"prompt": modo_args[0], "env_extra": env_extra})
        return 0, respostas[min(len(chamadas), len(respostas)) - 1]

    monkeypatch.setattr(mod, "chamar_comando", _fake_chamar)
    monkeypatch.setattr(mod, "notificar", lambda _titulo, _texto: None)
    sha = "a" * 40
    guarda = {"origem": "https://loja.exemplo",
              "url": "http://127.0.0.1:19001",
              "sock": "/run/revisor-qa/x.sock",
              "bloqueados": ["POST /api/pagar"]}
    roteiro = ("alvo: https://loja.exemplo/a\n"
               "instancia: http://127.0.0.1:18000\n")
    roteiro_qa = mod._trocar_origem(
        roteiro, "https://loja.exemplo", guarda["url"])
    assert mod._executar_qa_agente(
        sha, str(repo), roteiro_qa, "versionado", "1/1", None, None,
        None, 0, {}, guardas=[guarda]) == 0
    assert len(chamadas) == 2
    alvos = {"REVISOR_QA_ALVOS": "19001=/run/revisor-qa/x.sock"}
    assert chamadas[0]["env_extra"] == alvos
    assert chamadas[1]["env_extra"] == alvos
    # o roteiro só traz o porteiro; a origem real aparece apenas na seção
    # que marca o porteiro como produção (inalcançável direto: rede fechada)
    assert "alvo: https://loja.exemplo" not in chamadas[0]["prompt"]
    assert "alvo: http://127.0.0.1:19001/a" in chamadas[0]["prompt"]
    assert ("http://127.0.0.1:19001 = https://loja.exemplo"
            in chamadas[0]["prompt"])
    assert mod.QA_REDE_PROMPT in chamadas[0]["prompt"]
    assert mod.QA_REDE_PROMPT in chamadas[1]["prompt"]
    relatorio = (mod.base_dir() / "qa" / f"{sha}.md").read_text(
        encoding="utf-8")
    assert "VIOLAÇÃO: o QA tentou 1" in relatorio
    assert "POST /api/pagar" in relatorio


def test_prompt_marca_porteiro_publico_como_producao() -> None:
    """Porteiro de alvo público escuta em 127.0.0.1, mas não é host local."""
    publicas = [
        {"origem": "https://loja.exemplo", "url": "http://127.0.0.1:4111"},
        {"origem": "http://localhost:3000", "url": "http://127.0.0.1:4222"},
    ]
    roteiro = "ESPERA: 0\nhttp://127.0.0.1:4111/ e http://127.0.0.1:4222/"
    for texto in (
            mod.montar_prompt_qa(roteiro, None, None, "a" * 40, "versionado",
                                "", None, rede=True, publicas=publicas),
            mod.montar_prompt_verificacao(
                [{"titulo": "t", "severidade": "ALTA", "prova": "p"}],
                roteiro, None, rede=True, publicas=publicas)):
        assert "http://127.0.0.1:4111 = https://loja.exemplo" in texto
        assert "PUBLICADO, não host local" in texto
        assert "4222 = http://localhost:3000" not in texto
    so_local = [{"origem": "http://localhost:3000",
                 "url": "http://127.0.0.1:4222"}]
    assert "PUBLICADO" not in mod.montar_prompt_qa(
        roteiro, None, None, "a" * 40, "versionado", "", None, rede=True,
        publicas=so_local)


def test_cmd_qa_exec_troca_origem_publica_pelo_porteiro(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """O agente recebe o roteiro já apontando para o porteiro, com as guardas."""
    roteiro = ("ESPERA: 0\nalvo: https://loja.exemplo/planos\n"
               "api: https://api.loja.exemplo/v1/status\n")
    visto: dict = {}

    def _fake_exec(sha, topo, roteiro_qa, origem, *args, guardas=None,
                   **kwargs):
        visto["roteiro"] = roteiro_qa
        visto["guardas"] = [dict(g) for g in guardas or []]
        return 0

    monkeypatch.setattr(mod, "qa_ligado", lambda _sha: True)
    monkeypatch.setattr(mod, "aceite_commits", lambda _novos: None)
    monkeypatch.setattr(mod, "resolver_roteiro_qa",
                        lambda _sha, _topo: ("ok", roteiro, "versionado", ""))
    monkeypatch.setattr(mod, "_esperar_qa_liberar",
                        lambda *_a, **_k: (True, ""))
    cfg_real = mod.cfg
    monkeypatch.setattr(
        mod, "cfg", lambda nome, *a, **k: "1" if nome == "qaPronto"
        else cfg_real(nome, *a, **k))
    monkeypatch.setattr(mod, "ler_qa_armadilhas", lambda *_a: None)
    monkeypatch.setattr(mod, "ler_comportamentos_qa", lambda *_a: None)
    monkeypatch.setattr(mod, "interpretar_local_qa", lambda _r: None)
    monkeypatch.setattr(mod, "_executar_qa_agente", _fake_exec)
    assert mod._cmd_qa_exec("a" * 40, "/nao/existe", None, None, [], 0) == 0
    origens = {g["origem"]: g["url"] for g in visto["guardas"]}
    assert set(origens) == {"https://loja.exemplo",
                            "https://api.loja.exemplo"}
    assert "loja.exemplo" not in visto["roteiro"]
    assert f"alvo: {origens['https://loja.exemplo']}/planos" in visto["roteiro"]
    assert (f"api: {origens['https://api.loja.exemplo']}/v1/status"
            in visto["roteiro"])


# --------------- guarda nova: cartão, só leitura em alvo público, encerrar

def test_luhn_e_deteccao_de_cartao() -> None:
    """Cartão só cai com campo explícito ou número com Luhn e bandeira."""
    assert mod._luhn_ok("4111111111111111") is True
    assert mod._luhn_ok("4111111111111112") is False
    assert mod._luhn_ok("") is False
    assert mod._luhn_ok("4111a") is False
    for texto in ("4111 1111 1111 1111", "4111-1111-1111-1111",
                  '"cvv": "123"', "numero_cartao=1"):
        assert mod._tem_cartao(texto) is True, texto
    for texto in ("1732888888888", "4111111111111112",
                  "4444444444444444", "abc"):
        assert mod._tem_cartao(texto) is False, texto
    # Luhn válido, mas 1º dígito fora das bandeiras (2-6): não é cartão
    assert mod._luhn_ok("1234567890123452") is True
    assert mod._tem_cartao("1234567890123452") is False
    assert mod._corpo_tem_cartao(
        b'{"\\u0063vv":"123"}', "application/json") is True
    json_utf16 = ('{"numero":"4111111111111111","cvv":"123"}'
                  .encode("utf-16"))
    assert mod._corpo_tem_cartao(json_utf16, "application/json") is True
    multipart = (b'--b\r\nContent-Disposition: form-data; name="cvv"'
                 b'\r\n\r\n123\r\n--b--\r\n')
    assert mod._corpo_tem_cartao(
        multipart, "multipart/form-data; boundary=b") is True


def test_query_sensivel_por_campo_e_por_valor() -> None:
    """Campo sensível (nome ou sufixo) e valor pessoal/CPF/e-mail caem."""
    for caminho in ("/a?senha=x", "/a?user_email=x",
                    "/a?q=fulano@exemplo.com", "/a?doc=123.456.789-09",
                    "/a?newPassword=1"):
        assert mod._query_sensivel(caminho) is True, caminho
    for caminho in ("/cardapio?pagina=2", "/a?q=pizza&_=1732888888888",
                    "/a"):
        assert mod._query_sensivel(caminho) is False, caminho


def _servidor_registrador() -> tuple[object, int, dict]:
    """Backend HTTP fake que registra método/caminho/corpo e responde 200."""
    import http.server
    import threading

    estado: dict = {"recebidos": []}

    class _Handler(http.server.BaseHTTPRequestHandler):
        """Anota a requisição recebida e devolve `ok`."""

        def _responder(self, status: int, corpo: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def _guardar(self) -> None:
            tamanho = int(self.headers.get("Content-Length") or 0)
            corpo = self.rfile.read(tamanho) if tamanho else b""
            estado["recebidos"].append((self.command, self.path, corpo))

        def do_GET(self) -> None:
            self._guardar()
            self._responder(200, b"ok")

        def do_POST(self) -> None:
            self._guardar()
            self._responder(200, b"ok")

        def do_PUT(self) -> None:
            self._guardar()
            self._responder(200, b"ok")

        def do_DELETE(self) -> None:
            self._guardar()
            self._responder(200, b"ok")

        def log_message(self, *args: object) -> None:
            pass

    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    servidor.daemon_threads = True
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    return servidor, int(servidor.server_address[1]), estado


def test_guarda_somente_leitura_barra_escrita_credencial_e_query() -> None:
    """Alvo público só lê: escrita, Authorization e query sensível dão 403."""
    import urllib.parse

    servidor, porta, estado = _servidor_registrador()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None,
                                  somente_leitura=True) as guarda:
            pg = int(urllib.parse.urlsplit(guarda["url"]).port or 0)
            assert _pedir(pg, "GET", "/")[0] == 200
            for metodo in ("POST", "PUT", "DELETE"):
                assert _pedir(pg, metodo, "/form", b"x=1")[0] == 403
            assert estado["recebidos"] == [("GET", "/", b"")]
            assert guarda["bloqueados"] == [
                "POST /form [escrita em alvo público]",
                "PUT /form [escrita em alvo público]",
                "DELETE /form [escrita em alvo público]"]
            status, _corpo, _cab = _pedir_com(
                pg, "GET", "/", {"Authorization": "Bearer x"})
            assert status == 403
            assert guarda["bloqueados"][-1] == (
                "GET / [credencial em alvo público]")
            status, _corpo, _cab = _pedir(pg, "GET", "/busca?senha=segredo123")
            assert status == 403
            registro = " ".join(guarda["bloqueados"])
            assert "segredo123" not in registro
            assert "senha=" not in registro
            assert guarda["bloqueados"][-1] == (
                "GET /busca [dado sensível em alvo público]")
            assert _pedir(pg, "GET", "/cardapio?pagina=2")[0] == 200
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_guarda_local_barra_cartao_no_corpo() -> None:
    """Cartão no corpo cai mesmo sem palavra de pagamento no caminho."""
    import urllib.parse

    servidor, porta, estado = _servidor_registrador()
    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            pg = int(urllib.parse.urlsplit(guarda["url"]).port or 0)
            for corpo in (b'{"numero": "4111 1111 1111 1111"}',
                          b'{"cvv": "123"}',
                          b"card_number=4111111111111111"):
                assert _pedir(pg, "POST", "/api/pedido", corpo)[0] == 403
            json_escape = b'{"\\u0063vv":"123"}'
            assert _pedir(pg, "POST", "/api/pedido", json_escape,
                          {"Content-Type": "application/json"})[0] == 403
            boundary = "qa-boundary"
            multipart = (f"--{boundary}\r\n"
                         'Content-Disposition: form-data; name="cvv"\r\n\r\n'
                         "123\r\n"
                         f"--{boundary}--\r\n").encode()
            assert _pedir(pg, "POST", "/api/pedido", multipart,
                          {"Content-Type":
                           f"multipart/form-data; boundary={boundary}"})[0] == 403
            assert estado["recebidos"] == []
            assert guarda["bloqueados"] == [
                "POST /api/pedido [dado de cartão]"] * 5
            assert all("4111" not in linha
                       for linha in guarda["bloqueados"])
            assert _pedir(pg, "POST", "/api/pedido",
                          b'{"ts": 1732888888888}')[0] == 200
            assert estado["recebidos"][-1] == (
                "POST", "/api/pedido", b'{"ts": 1732888888888}')
            assert _pedir(pg, "POST", "/pagar", b'{"x": 1}')[0] == 403
            assert guarda["bloqueados"][-1] == "POST /pagar"
            # na query também, mesmo em GET de alvo local
            assert _pedir(pg, "GET", "/api/x?n=4111111111111111")[0] == 403
            assert guarda["bloqueados"][-1] == "GET /api/x [dado de cartão]"
            assert _pedir(pg, "GET", "/api/x?n=1234567890123452")[0] == 200
    finally:
        servidor.shutdown()
        servidor.server_close()


def _servidor_mudo() -> tuple[socket.socket, int, dict]:
    """Backend TCP que aceita as conexões e nunca responde."""
    import threading

    estado: dict = {"aceitos": [], "parar": False}
    servidor = socket.socket()
    servidor.bind(("127.0.0.1", 0))
    servidor.listen()
    servidor.settimeout(0.1)

    def _aceitar() -> None:
        while not estado["parar"]:
            try:
                conexao, _endereco = servidor.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            estado["aceitos"].append(conexao)

    estado["thread"] = threading.Thread(target=_aceitar, daemon=True)
    estado["thread"].start()
    return servidor, int(servidor.getsockname()[1]), estado


def test_guarda_encerra_conexoes_penduradas() -> None:
    """Sair da guarda derruba cliente e destino e não deixa thread viva."""
    import threading
    import urllib.parse

    servidor, porta, estado = _servidor_mudo()
    resultado: dict = {}

    def _get_preso(porta_guarda: int) -> None:
        try:
            resultado["status"] = _pedir(porta_guarda, "GET", "/")[0]
        except Exception as exc:  # conexão derrubada no fechamento: esperado
            resultado["erro"] = repr(exc)

    try:
        with mod._guarda_local_qa(f"http://127.0.0.1:{porta}", None) as guarda:
            pg = int(urllib.parse.urlsplit(guarda["url"]).port or 0)
            thread = threading.Thread(target=_get_preso, args=(pg,),
                                      daemon=True)
            thread.start()
            limite = time.monotonic() + 5
            while not estado["aceitos"] and time.monotonic() < limite:
                time.sleep(0.02)
            assert estado["aceitos"], "o GET não chegou ao destino"
            cliente_tcp = socket.create_connection(("127.0.0.1", pg), timeout=5)
            cliente_tcp.sendall(b"GET / HTTP/1.1\r\n")
            cliente_unix = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            cliente_unix.settimeout(5)
            assert guarda["sock"]
            cliente_unix.connect(guarda["sock"])
            cliente_unix.sendall(b"GET / HTTP/1.1\r\n")
            limite = time.monotonic() + 5
            while (sum(1 for tema in threading.enumerate()
                       if tema.name.startswith("qa-guarda-")) < 3
                   and time.monotonic() < limite):
                time.sleep(0.02)
            assert sum(1 for tema in threading.enumerate()
                       if tema.name.startswith("qa-guarda-")) >= 3
            inicio = time.monotonic()
        duracao = time.monotonic() - inicio
        assert duracao <= 6, f"guarda demorou {duracao:.1f}s para encerrar"
        thread.join(5)
        assert not thread.is_alive()
        assert resultado  # respondeu 502 ou caiu a conexão, sem pendurar
        assert not any(tema.name.startswith("qa-guarda-") and tema.is_alive()
                       for tema in threading.enumerate())
        for cliente in (cliente_tcp, cliente_unix):
            try:
                assert cliente.recv(1) == b""
            except OSError:
                pass
            cliente.close()
    finally:
        estado["parar"] = True
        estado["thread"].join(5)
        servidor.close()
        for conexao in estado["aceitos"]:
            conexao.close()


def test_guarda_encerra_socket_da_resposta_apos_cabecalhos(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Fecha o socket transferido à resposta quando o corpo fica incompleto."""
    import threading
    import urllib.parse

    servidor = socket.socket()
    servidor.bind(("127.0.0.1", 0))
    servidor.listen()
    servidor.settimeout(5)
    cabecalhos_enviados = threading.Event()
    leitura_corpo = threading.Event()
    liberar_destino = threading.Event()
    leitura_real = mod.http.client.HTTPResponse.read

    def _ler_resposta(resposta, *args, **kwargs):
        if resposta.length == 100:
            leitura_corpo.set()
        return leitura_real(resposta, *args, **kwargs)

    monkeypatch.setattr(mod.http.client.HTTPResponse, "read", _ler_resposta)

    def _destino() -> None:
        conexao, _ = servidor.accept()
        with conexao:
            conexao.settimeout(5)
            requisicao = b""
            while b"\r\n\r\n" not in requisicao:
                requisicao += conexao.recv(4096)
            conexao.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 100\r\n\r\nx")
            cabecalhos_enviados.set()
            liberar_destino.wait(10)

    thread_destino = threading.Thread(target=_destino, daemon=True)
    thread_destino.start()
    resultado: dict = {}

    def _get(porta_guarda: int) -> None:
        try:
            resultado["status"] = _pedir(porta_guarda, "GET", "/")[0]
        except Exception as exc:
            resultado["erro"] = repr(exc)

    try:
        with mod._guarda_local_qa(
                f"http://127.0.0.1:{servidor.getsockname()[1]}", None) as guarda:
            pg = int(urllib.parse.urlsplit(guarda["url"]).port or 0)
            cliente = threading.Thread(target=_get, args=(pg,), daemon=True)
            cliente.start()
            assert cabecalhos_enviados.wait(5)
            assert leitura_corpo.wait(5)
            inicio = time.monotonic()
        assert time.monotonic() - inicio <= 6
        cliente.join(3)
        assert not cliente.is_alive()
        assert resultado
    finally:
        liberar_destino.set()
        servidor.close()
        thread_destino.join(5)


def test_guardas_publicas_abrem_com_somente_leitura(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """A guarda pública é somente leitura e barra POST de ponta a ponta."""
    import urllib.parse

    servidor, porta, estado = _servidor_registrador()
    real = mod._guarda_local_qa
    vistos: list[bool] = []

    def _espiao(destino, extra, somente_leitura=False):
        vistos.append(somente_leitura)
        return real(destino, extra, somente_leitura=somente_leitura)

    monkeypatch.setattr(mod, "_guarda_local_qa", _espiao)
    roteiro = f"alvo: http://127.0.0.1:{porta}/form\n"
    try:
        with mod._guardas_publicas_qa(roteiro, None, None) as guardas:
            assert vistos == [True]
            assert len(guardas) == 1
            pg = int(urllib.parse.urlsplit(guardas[0]["url"]).port or 0)
            assert _pedir(pg, "POST", "/form", b"x=1")[0] == 403
            assert estado["recebidos"] == []
            assert guardas[0]["bloqueados"] == [
                "POST /form [escrita em alvo público]"]
    finally:
        servidor.shutdown()
        servidor.server_close()
