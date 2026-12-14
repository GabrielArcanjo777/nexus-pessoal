"""Rotas HTTP da Central de Integrações.

Separado do dashboard para manter o handler enxuto. As rotas reutilizam as
mesmas proteções do painel (loopback, Host, Origin, CSRF, JSON e limite de 1
MiB), conferidas antes de qualquer chamada aqui.

Honestidade dos retornos:
- `state` vem do registro real (não de uma lista fixa);
- `test_result` só existe depois de `test()` ter executado de fato;
- conector não configurado responde o motivo real, nunca um resultado simulado.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from .integration_center import IntegrationCenter, IntegrationError, IntegrationOrchestrator

PROVIDER_ROUTE = re.compile(
    r"^/api/integrations/([a-z0-9][a-z0-9_-]{0,63})/(configure|authorize|test|revoke|grant|execute|history)$"
)
PROVIDER_GET = re.compile(r"^/api/integrations/([a-z0-9][a-z0-9_-]{0,63})$")


def _workspace(storage) -> Path:
    return Path(storage.data_dir)


def _make_import_handler(storage):
    """Importação manual de exportação autorizada (ChatGPT/Claude).

    Nunca é sincronização automática: o arquivo vem do usuário, a leitura é
    deduplicada pelo hash de conteúdo e a consolidação na memória só acontece
    quando o operador envia `approve=true` após revisar os itens.
    """

    def handle(config: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
        from .importers.pipeline import ImportPipeline
        from .integration_center import IntegrationError

        path = str(config.get("export_path") or "")
        if not path:
            raise IntegrationError("export_path não configurado na integração.",
                                   kind="configuration_incomplete")
        project = str(arguments.get("project") or "") or None
        pipeline = ImportPipeline(storage)
        report = pipeline.run(path, project=project, force=bool(arguments.get("force")))
        if not report.get("available"):
            raise IntegrationError(str(report.get("reason") or "exportação ilegível."),
                                   kind="not_found", status=404)
        report["mode"] = "manual_import"
        report["automatic_sync"] = False
        batch = str(report.get("batch") or "")
        if project and report.get("staged"):
            report["assigned_project"] = project
        if arguments.get("approve"):
            report["consolidated"] = pipeline.decide(
                batch=batch, approve=True, decided_by="human:dashboard",
                human=True, project=project)
            report["pending_review"] = False
        else:
            report["pending_review"] = True
            report["staged_preview"] = [
                {key: item.get(key) for key in
                 ("id", "kind", "project", "title", "confidence", "reliability",
                  "source_date", "source_type", "flags")}
                for item in pipeline.items(batch=batch, status="staged", limit=20)]
            report["staged_total"] = len(pipeline.items(batch=batch, status="staged", limit=1000))
            report["next_step"] = ("Revise os itens em staged e reenvie com approve=true "
                                   "para consolidar na memória do projeto.")
        return report

    return handle


def build_center(storage, owner: str = "local", *, transport=None,
                 import_handler=None) -> IntegrationCenter:
    return IntegrationCenter(storage, _workspace(storage), owner=owner,
                             transport=transport,
                             import_handler=import_handler or _make_import_handler(storage))


def build_orchestrator(center: IntegrationCenter) -> IntegrationOrchestrator:
    return IntegrationOrchestrator(center)


def handle_get(path: str, params: dict[str, str], *, storage, owner: str,
               respond_json: Callable[[Any, int], None],
               respond_error: Callable[[str, int], None]) -> bool:
    """Atende rotas GET da Central de Integrações. Devolve True se tratou."""
    if path == "/api/integrations":
        try:
            center = build_center(storage, owner)
            catalog = center.catalog()
            respond_json({
                "owner": center.owner,
                "vault": {"available": center.vault.available(),
                          "key_source": center.vault.key_source},
                "integrations": catalog,
                "counts": {
                    "total": len(catalog),
                    "healthy": sum(1 for item in catalog if item["state"] == "healthy"),
                    "configured": sum(1 for item in catalog if item["configured"]),
                },
            }, 200)
        except IntegrationError as error:
            respond_error(str(error), error.status)
        return True

    if path == "/api/integrations/plan":
        objective = (params.get("objective") or "").strip()
        if not objective or len(objective) > 2000:
            respond_error("objective é obrigatório (até 2.000 caracteres).", 400)
            return True
        center = build_center(storage, owner)
        plan = build_orchestrator(center).plan(
            objective, project=params.get("project") or None,
            agent=params.get("agent") or None)
        respond_json(plan, 200)
        return True

    match = PROVIDER_GET.match(path)
    if match:
        center = build_center(storage, owner)
        try:
            respond_json(center.status(match.group(1)), 200)
        except IntegrationError as error:
            respond_error(str(error), error.status)
        return True

    route = PROVIDER_ROUTE.match(path)
    if route and route.group(2) == "history":
        center = build_center(storage, owner)
        try:
            respond_json({"provider": route.group(1),
                          "history": center.history(route.group(1), limit=50)}, 200)
        except IntegrationError as error:
            respond_error(str(error), error.status)
        return True

    return False


def handle_post(path: str, payload: dict[str, Any], *, storage, owner: str,
                respond_json: Callable[[Any, int], None],
                respond_error: Callable[[str, int], None]) -> bool:
    """Atende rotas POST da Central de Integrações. Devolve True se tratou."""
    if path == "/api/integrations/plan":
        objective = str(payload.get("objective") or "").strip()
        if not objective or len(objective) > 2000:
            respond_error("objective é obrigatório (até 2.000 caracteres).", 400)
            return True
        center = build_center(storage, owner)
        plan = build_orchestrator(center).plan(
            objective,
            project=str(payload.get("project") or "") or None,
            agent=str(payload.get("agent") or "") or None)
        respond_json(plan, 200)
        return True

    route = PROVIDER_ROUTE.match(path)
    if not route:
        return False
    provider, action = route.group(1), route.group(2)
    center = build_center(storage, owner)
    try:
        if action == "configure":
            config = payload.get("config")
            secret = payload.get("secret")
            if secret is not None and not isinstance(secret, str):
                respond_error("secret deve ser texto.", 400)
                return True
            if config is not None and not isinstance(config, dict):
                respond_error("config deve ser um objeto.", 400)
                return True
            if config is None and secret is None:
                respond_error("Envie config e/ou secret.", 400)
                return True
            respond_json(center.configure(provider, config=config, secret=secret), 200)
        elif action == "authorize":
            respond_json(center.authorize(provider), 200)
        elif action == "test":
            respond_json(center.test(provider), 200)
        elif action == "revoke":
            respond_json(center.revoke(provider, forget=bool(payload.get("forget"))), 200)
        elif action == "grant":
            projects = payload.get("projects")
            agents = payload.get("agents")
            if projects is not None and not isinstance(projects, list):
                respond_error("projects deve ser lista.", 400)
                return True
            if agents is not None and not isinstance(agents, list):
                respond_error("agents deve ser lista.", 400)
                return True
            respond_json(center.grant(provider, projects=projects, agents=agents), 200)
        else:  # execute
            operation = str(payload.get("operation") or "").strip()
            arguments = payload.get("arguments") or {}
            if not operation:
                respond_error("operation é obrigatória.", 400)
                return True
            if not isinstance(arguments, dict):
                respond_error("arguments deve ser objeto.", 400)
                return True
            respond_json(center.execute(
                provider, operation, arguments,
                project=str(payload.get("project") or "") or None,
                agent=str(payload.get("agent") or "") or None,
                approved=bool(payload.get("approved")),
            ), 200)
    except IntegrationError as error:
        respond_error(str(error), error.status)
    except Exception:
        respond_error("Falha interna na Central de Integrações. Consulte os registros locais.", 500)
    return True


__all__ = ["build_center", "build_orchestrator", "handle_get", "handle_post"]
