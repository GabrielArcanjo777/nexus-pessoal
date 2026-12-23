"""Monta a biblioteca de skills a partir dos repositórios originais.

    python scripts/trazer_skills.py <pasta para baixar>

O texto entra como o autor escreveu. Só saem o cabeçalho YAML e os comentários HTML, e os arquivos de apoio
escolhidos vão no fim, porque no NEXUS a IA não abre arquivo. Leia o que mudou antes de guardar uma versão nova.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

PROPRIAS = Path(__file__).with_name("skills_proprias")
DESTINO = Path(__file__).resolve().parents[1] / "agent" / "static" / "skills"
GRUPOS = {"programacao": "Programação", "arquitetura": "Arquitetura", "nuvem": "Nuvem", "redes": "Redes", "automacao": "Automação", "cyber": "Cyber e conformidade",
          "aprendizado": "Aprendizado", "tela": "Tela e texto", "projeto": "Planejar e entregar"}
AUTOR = {"obra/superpowers": "Superpowers", "mattpocock/skills": "Matt Pocock", "addyosmani/agent-skills": "Addy Osmani", "getsentry/skills": "Sentry", "vercel-labs/agent-skills": "Vercel",
         "vercel-labs/web-interface-guidelines": "Vercel", "anthropics/skills": "Anthropic", "anthropics/knowledge-work-plugins": "Anthropic", "openai/skills": "OpenAI",
         "github/awesome-copilot": "GitHub", "supabase/agent-skills": "Supabase", "coreyhaines31/marketingskills": "Corey Haines", "blader/humanizer": "Siqi Chen", "aws/agent-toolkit-for-aws": "AWS",
         "hashicorp/agent-skills": "HashiCorp", "grafana/skills": "Grafana", "wshobson/agents": "Seth Hobson", "msitarzewski/agency-agents": "Agency Agents",
         "olandodeflexy/cisco-network-ops-skill": "Cisco Network Ops", "TerminalSkills/skills": "Terminal Skills", "mukul975/Anthropic-Cybersecurity-Skills": "Mahipal"}
SUPER, MATT, ADDY, SENTRY, VERCEL, REGRAS, ANTHROPIC, TRABALHO, OPENAI, GITHUB, SUPABASE, COREY, HUMANO, AWS, HASHI, GRAFANA, HOBSON, AGENCIA, CISCO, TERMINAL, MAHIPAL = AUTOR
PG = ["query-missing-indexes", "query-composite-indexes", "query-index-types", "schema-data-types", "schema-foreign-key-indexes", "schema-primary-keys", "schema-constraints",
      "data-n-plus-one", "data-pagination", "data-upsert", "lock-short-transactions", "security-rls-basics", "conn-pooling"]
NOMES = {"command.md": "web-interface-guidelines", "engineering-network-engineer.md": "network-engineer"}
PROPRIA = "nexus"
# área, título, para que serve, repositório, arquivo principal, apoio
ESCOLHIDAS = [
    ("programacao", "Teste primeiro", "Escreve o teste, vê falhar e só então o código.", MATT, "skills/engineering/tdd/SKILL.md", ["tests.md", "mocking.md"]),
    ("programacao", "Achar a causa do bug", "Procura a origem antes de propor conserto.", SUPER, "skills/systematic-debugging/SKILL.md", []),
    ("programacao", "Revisão de código", "O roteiro de revisão dos engenheiros da Sentry.", SENTRY, "skills/code-review/SKILL.md", []),
    ("programacao", "Simplificar código", "Deixa mais claro sem mudar o que faz.", SENTRY, "skills/code-simplifier/SKILL.md", []),
    ("programacao", "Spring Boot", "Camadas, injeção, API REST e dados.", GITHUB, "skills/java-springboot/SKILL.md", ["references/rest-api.md"]),
    ("programacao", "Testes em Java", "JUnit: nomes, parâmetros e isolamento.", GITHUB, "skills/java-junit/SKILL.md", []),
    ("programacao", "React e Next.js", "As regras de desempenho da engenharia da Vercel.", VERCEL, "skills/react-best-practices/SKILL.md", []),
    ("programacao", "Postgres", "Índice, tipo de dado, paginação e trava.", SUPABASE, "skills/supabase-postgres-best-practices/SKILL.md", [f"references/{n}.md" for n in PG]),
    ("programacao", "Revisão de SQL", "Segurança, velocidade e clareza da consulta.", GITHUB, "skills/sql-code-review/SKILL.md", []),
    ("programacao", "Documentação", "Tutorial, guia, referência ou explicação, cada um no seu lugar.", GITHUB, "skills/documentation-writer/SKILL.md", []),
    ("arquitetura", "Padrões de arquitetura", "Camadas limpas, portas e adaptadores e DDD.", HOBSON, "plugins/backend-development/skills/architecture-patterns/SKILL.md", []),
    ("arquitetura", "Desenho do código", "Módulos com pouca porta de entrada e muito por dentro.", MATT, "skills/engineering/codebase-design/SKILL.md", []),
    ("arquitetura", "API bem desenhada", "Contrato, erro, versão e validação.", ADDY, "skills/api-and-interface-design/SKILL.md", []),
    ("arquitetura", "Microsserviços", "Onde separar, como conversar e o que fazer quando um cai.", HOBSON, "plugins/backend-development/skills/microservices-patterns/SKILL.md", []),
    ("arquitetura", "Registrar a decisão", "Opções, troca e motivo, no formato ADR.", TRABALHO, "engineering/skills/architecture/SKILL.md", []),
    ("nuvem", "AWS bem arquitetada", "Os seis pilares, item por item.", GITHUB, "skills/aws-well-architected-review/SKILL.md", []),
    ("nuvem", "Permissões na AWS", "IAM: os erros que as IAs mais cometem.", AWS, "skills/core-skills/aws-iam/SKILL.md", []),
    ("nuvem", "Custo na nuvem", "Tamanho certo, reserva, alerta e etiqueta.", HOBSON, "plugins/cloud-infrastructure/skills/cost-optimization/SKILL.md", []),
    ("nuvem", "Terraform", "O guia de estilo da própria HashiCorp.", HASHI, "plugins/terraform/skills/terraform-style-guide/SKILL.md", []),
    ("nuvem", "Docker", "Imagem menor, em etapas e sem root.", GITHUB, "skills/multi-stage-dockerfile/SKILL.md", []),
    ("nuvem", "Kubernetes", "Manifesto com limite, checagem e segurança.", HOBSON, "plugins/kubernetes-operations/skills/k8s-manifest-generator/SKILL.md", []),
    ("redes", "Engenheiro de redes", "Cisco, Juniper e Palo Alto: VLAN, OSPF, BGP e NAT, com volta atrás.", AGENCIA, "engineering/engineering-network-engineer.md", []),
    ("redes", "Mudança em rede Cisco", "Risco, evidência, validação e retorno antes de mexer.", CISCO, "skills/cisco-network-ops/SKILL.md", []),
    ("redes", "VPN com WireGuard", "Servidor, clientes, túnel entre filiais e DNS.", TERMINAL, "skills/wireguard/SKILL.md", []),
    ("automacao", "Zabbix", "Template, item, gatilho, descoberta e API. Versões 7.0 e 7.4.", TERMINAL, "skills/zabbix/SKILL.md", []),
    ("automacao", "Prometheus e Grafana", "Consultas PromQL que não mentem.", GRAFANA, "skills/grafana-core/promql/SKILL.md", ["references/patterns.md"]),
    ("automacao", "Ansible", "Inventário, playbook, papel, cofre e troca em lotes.", TERMINAL, "skills/ansible/SKILL.md", []),
    ("automacao", "n8n", "Fluxos com webhook, agenda e código.", TERMINAL, "skills/n8n/SKILL.md", []),
    ("automacao", "GitHub Actions seguro", "Fecha as brechas do CI.", GITHUB, "skills/github-actions-hardening/SKILL.md", []),
    ("automacao", "Script em Bash", "Que para no erro e pode rodar duas vezes.", HOBSON, "plugins/shell-scripting/skills/bash-defensive-patterns/SKILL.md", ["references/details.md"]),
    ("cyber", "Código seguro", "Entrada, login, segredo e dependência, já na hora de escrever.", ADDY, "skills/security-and-hardening/SKILL.md", []),
    ("cyber", "Revisão de segurança", "Procura falha que dá para explorar no código.", GITHUB, "skills/security-review/SKILL.md", ["references/vuln-categories.md"]),
    ("cyber", "Modelo de ameaças", "Quem ataca, por onde e o que proteger primeiro.", OPENAI, "skills/.curated/security-threat-model/SKILL.md", ["references/security-controls-and-assets.md"]),
    ("cyber", "Spring Security", "Login, JWT, CSRF, CORS e senha.", GITHUB, "skills/spring-security/SKILL.md",
     ["references/csrf-cors-sessions-headers.md", "references/oauth2-resource-server-jwt.md", "references/password-encoding.md", "references/review-checklist.md"]),
    ("cyber", "Triagem de incidente", "Classifica o alerta, dá prioridade e diz para quem vai.", MAHIPAL, "skills/triaging-security-incident/SKILL.md", []),
    ("cyber", "LGPD no código", "Dado pessoal no Brasil: coleta, direitos, prazo e vazamento.", PROPRIA, "lgpd-no-codigo.md", []),
    ("cyber", "Leis de privacidade", "GDPR, CCPA e contrato com fornecedor de dados.", TRABALHO, "legal/skills/compliance-check/SKILL.md", []),
    ("aprendizado", "Prova e certificação", "Ensina um assunto por vez, faz questão e corrige.", PROPRIA, "prova-e-certificacao.md", []),
    ("aprendizado", "Mentor de programação", "Guia com perguntas em vez de dar a resposta.", GITHUB, "skills/mentoring-juniors/SKILL.md", []),
    ("aprendizado", "Aulas curtas", "Monta uma trilha pelo seu objetivo e puxa pela memória.", MATT, "skills/productivity/teach/SKILL.md", []),
    ("aprendizado", "Código vira tutorial", "Comenta o código e escreve o passo a passo.", GITHUB, "skills/comment-code-generate-a-tutorial/SKILL.md", []),
    ("tela", "Design de tela", "Direção visual própria, sem cara de modelo pronto.", ANTHROPIC, "skills/frontend-design/SKILL.md", []),
    ("tela", "Regras de interface", "Foco, formulário, animação e toque, item por item.", REGRAS, "command.md", []),
    ("tela", "Acessibilidade", "Teclado, leitor de tela e contraste.", ADDY, "skills/accessibility-engineering/SKILL.md", []),
    ("tela", "Textos da tela", "Botão, erro e tela vazia que ajudam a pessoa.", TRABALHO, "design/skills/ux-copy/SKILL.md", []),
    ("tela", "Texto de venda", "Página que explica e convence.", COREY, "skills/copywriting/SKILL.md", []),
    ("tela", "SEO", "O que impede o site de aparecer na busca.", COREY, "skills/seo-audit/SKILL.md", []),
    ("tela", "Tirar a cara de IA", "Corta os vícios de texto gerado.", HUMANO, "SKILL.md", []),
    ("projeto", "Me questione antes", "Faz as perguntas difíceis antes de começar.", MATT, "skills/productivity/grilling/SKILL.md", []),
    ("projeto", "Antes de publicar", "Lista do que conferir antes do deploy.", TRABALHO, "engineering/skills/deploy-checklist/SKILL.md", []),
    ("projeto", "Caiu em produção", "Gravidade, avisos e relatório sem culpado.", TRABALHO, "engineering/skills/incident-response/SKILL.md", []),
]


def baixar(origem: Path) -> None:
    origem.mkdir(parents=True, exist_ok=True)
    for repo in dict.fromkeys(e[3] for e in ESCOLHIDAS if e[3] != PROPRIA):
        pasta = origem / repo.replace("/", "__")
        if not pasta.exists():
            subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "clone", "-q", "--depth", "1", f"https://github.com/{repo}", str(pasta)], check=True)


def licenca_de(texto: str, repo: str) -> str:
    for marca, tipo in (("Mozilla Public License", "MPL-2.0"), ("Apache License", "Apache-2.0"), ("Permission is hereby granted, free of charge", "MIT")):
        if marca in texto:
            return tipo
    raise SystemExit(f"{repo}: licença que não conheço. Leia antes de usar.")


def limpo(texto: str) -> str:
    texto = re.sub(r"\A---\n.*?\n---\n", "", texto.replace("\r\n", "\n").lstrip("\ufeff"), flags=re.S)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"<!--.*?-->", "", texto, flags=re.S)).strip()


def main(origem: Path) -> None:
    DESTINO.mkdir(parents=True, exist_ok=True)
    indice = DESTINO / "biblioteca.json"
    antes = {i["id"]: i for i in json.loads(indice.read_text(encoding="utf-8"))["skills"]} if indice.exists() else {}
    textos_antes = {p.stem: p.read_text(encoding="utf-8") for p in DESTINO.glob("*.md")}
    itens, textos, licencas = [], {}, {}
    for grupo, titulo, serve, repo, arquivo, apoio in ESCOLHIDAS:
        item = {"grupo": grupo, "titulo": titulo, "serve": serve}
        if repo == PROPRIA:
            nome, texto = Path(arquivo).stem, (PROPRIAS / arquivo).read_text(encoding="utf-8").strip()
            item |= {"autor": "NEXUS", "licenca": "", "fonte": "", "apoio": []}
        else:
            pasta = origem / repo.replace("/", "__")
            principal = pasta / arquivo
            texto = "\n\n".join([limpo(principal.read_text(encoding="utf-8")), *(limpo((principal.parent / a).read_text(encoding="utf-8")) for a in apoio)])
            nome = NOMES.get(principal.name) or (principal.parent.name if principal.parent != pasta else repo.split("/")[1])
            dela = next((p for p in (*principal.parent.glob("LICEN[SC]E*"), *pasta.glob("LICEN[SC]E*"))), None)
            # A Vercel declara MIT no README deste repositório, sem arquivo de licença.
            licenca = dela.read_text(encoding="utf-8").strip() if dela else "MIT" if repo == VERCEL else ""
            tipo = "MIT" if licenca == "MIT" else licenca_de(licenca, repo)
            versao = subprocess.run(["git", "-C", str(pasta), "rev-parse", "--short=10", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
            item |= {"autor": AUTOR[repo], "licenca": tipo, "fonte": f"https://github.com/{repo}/blob/{versao}/{arquivo}", "apoio": apoio}
            licencas.setdefault((repo, tipo), licenca)
        if nome in textos:
            raise SystemExit(f"Duas skills com o id {nome}.")
        textos[nome] = texto + "\n"
        if textos_antes.get(nome) == textos[nome] and nome in antes and antes[nome]["fonte"].split("/blob/")[0] == item["fonte"].split("/blob/")[0]:
            item["fonte"] = antes[nome]["fonte"]  # o texto não mudou: a versão que foi lida continua sendo a que vale
        itens.append({"id": nome, **item})
    for velho in DESTINO.glob("*.md"):
        velho.unlink()
    for nome, texto in textos.items():
        (DESTINO / f"{nome}.md").write_text(texto, encoding="utf-8", newline="\n")
    indice.write_text(json.dumps({"grupos": GRUPOS, "skills": itens}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    aviso = ["As skills desta pasta são dos autores abaixo, cada uma com a licença do autor. O NEXUS tirou o cabeçalho YAML e os comentários e juntou os arquivos de apoio no fim; o resto está como o autor escreveu.",
             "A origem e a versão de cada uma estão em biblioteca.json."]
    linha, inteiras = "=" * 78, {tipo: t for (_, tipo), t in licencas.items() if tipo != "MIT"}
    for (repo, tipo), texto in licencas.items():
        aviso.append(f"{linha}\nhttps://github.com/{repo} ({tipo})\n" + (f"Texto da {tipo} no fim deste arquivo." if tipo != "MIT" else texto if texto != "MIT" else "Licença MIT, declarada no README do repositório. Copyright (c) Vercel, Inc."))
    aviso += [f"{linha}\n{texto}" for texto in inteiras.values()]
    (DESTINO / "LICENCAS.txt").write_text("\n\n".join(aviso) + "\n", encoding="utf-8", newline="\n")
    mudaram = [n for n in textos if textos_antes.get(n) != textos[n]]
    print(len(itens), "skills,", sum(map(len, textos.values())), "letras. Mudaram:", ", ".join(mudaram) or "nenhuma")


if __name__ == "__main__":
    pasta = Path(sys.argv[1])
    baixar(pasta)
    main(pasta)
