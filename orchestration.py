import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential

TOKEN_SCOPE = "https://cognitiveservices.azure.com/.default"
ROUTES = {
    "voos": "Dúvidas e planejamento de voos, passagens, horários, conexões e bagagem aérea.",
    "carros": "Dúvidas e planejamento de aluguel de carros, retirada, devolução e condições do veículo.",
    "hoteis": "Dúvidas e planejamento de hospedagem, hotéis, quartos e estadias.",
    "servicos_adicionais": "Serviços complementares à viagem, como seguro, passeios, traslados e assistência.",
    "servico_ao_consumidor": "Atendimento ao consumidor, suporte, reclamações e pedidos gerais ou sem outra categoria clara.",
}
COMMON_INSTRUCTIONS = (
    "Responda em português e peça os detalhes necessários quando faltarem. "
    "Você não tem acesso a fornecedores, preços ou disponibilidade em tempo real e não pode realizar reservas ou outras ações. "
    "Não apresente informações não verificadas como fatos atuais nem afirme que uma reserva ou ação foi concluída."
)
INSTRUCTIONS = {
    "voos": f"Você é especialista em viagens aéreas. Ajude a planejar voos e esclarecer dúvidas sobre passagens e bagagem. {COMMON_INSTRUCTIONS}",
    "carros": f"Você é especialista em aluguel de carros. Ajude a avaliar veículos, retirada, devolução e condições de locação. {COMMON_INSTRUCTIONS}",
    "hoteis": f"Você é especialista em hospedagem. Ajude a avaliar hotéis, quartos e necessidades da estadia. {COMMON_INSTRUCTIONS}",
    "servicos_adicionais": f"Você é especialista em serviços adicionais de viagem, como seguro, passeios e traslados. {COMMON_INSTRUCTIONS}",
    "servico_ao_consumidor": f"Você é especialista em atendimento ao consumidor de viagens. Ajude com suporte, reclamações e dúvidas gerais. {COMMON_INSTRUCTIONS}",
}


class DecisionError(RuntimeError):
    pass


def resource_endpoint(project_endpoint: str) -> str:
    parsed = urlsplit(project_endpoint)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("FOUNDRY_PROJECT_ENDPOINT must be an HTTPS Foundry project URL")
    return f"{parsed.scheme}://{parsed.netloc}"


def select_route(text: str, project_endpoint: str, model: str, credential) -> str:
    return select_routes(text, project_endpoint, model, credential)["primary"]


def select_routes(text: str, project_endpoint: str, model: str, credential) -> dict:
    if not text.strip():
        raise ValueError("The request must contain text")
    payload = {
        "model": model,
        "state": text,
        "questions": {
            "specialist": {
                "type": "choice",
                "instructions": (
                    "Selecione o especialista para o assunto principal do pedido de viagem. "
                    "Escolha servico_ao_consumidor para atendimento, pedidos gerais ou quando nenhuma outra opção se encaixar claramente."
                ),
                "criteria": ROUTES,
            },
            **{
                route: {
                    "type": "noul",
                    "instructions": (
                        f"O pedido exige uma resposta deste especialista: {description} "
                        "Considere cada especialidade independentemente; um pedido pode precisar de várias."
                    ),
                }
                for route, description in ROUTES.items()
            },
        },
    }
    token = credential.get_token(TOKEN_SCOPE).token
    request = urllib.request.Request(
        f"{resource_endpoint(project_endpoint)}/providers/microsoft/v1/systemone",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        raise DecisionError(f"Decision API returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise DecisionError("Could not reach the Decision API") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DecisionError("Decision API returned invalid JSON") from exc

    answers = data.get("answers") if isinstance(data, dict) else None
    answer = answers.get("specialist") if isinstance(answers, dict) else None
    if not isinstance(answer, dict) or answer.get("type") != "choice":
        raise DecisionError("Decision API returned an invalid specialist answer")
    route = answer.get("choice")
    if not isinstance(route, str) or route not in ROUTES:
        raise DecisionError("Decision API returned an unsupported specialist")
    probabilities = {}
    for name in ROUTES:
        item = answers.get(name)
        value = item.get("noul") if isinstance(item, dict) and item.get("type") == "noul" else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise DecisionError(f"Decision API returned an invalid probability for {name}")
        probabilities[name] = value
    selected = [name for name in ROUTES if probabilities[name] >= 0.5]
    if route not in selected:
        selected.insert(0, route)
    return {"primary": route, "selected": selected, "probabilities": probabilities}


def run_workflow(text: str) -> str:
    result = run_workflow_details(text)
    return "\n\n".join(f"Selected agent: {item['route']}\n\n{item['text']}" for item in result["responses"])


def run_workflow_details(text: str) -> dict:
    endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    decision_model = os.environ.get("DECISION_MODEL_DEPLOYMENT", "decision-1-1")
    chat_model = os.environ.get("CHAT_MODEL_DEPLOYMENT", "gpt-5")
    with DefaultAzureCredential() as credential:
        decision = select_routes(text, endpoint, decision_model, credential)
        with AIProjectClient(endpoint=endpoint, credential=credential) as project:
            with project.get_openai_client() as client:
                responses = []
                for route in decision["selected"]:
                    response = client.responses.create(
                        model=chat_model,
                        instructions=(
                            INSTRUCTIONS[route]
                            + ' Responda somente com JSON válido: {"answer": "resposta ao cliente", '
                            '"recommendations": ["recomendação concreta"]}. '
                            "Inclua recomendações apenas quando houver informação suficiente; caso contrário use uma lista vazia."
                        ),
                        input=text,
                        store=False,
                    )
                    if response.status != "completed" or not response.output_text:
                        raise RuntimeError(f"Specialist response did not complete successfully (status: {response.status})")
                    try:
                        content = json.loads(response.output_text)
                    except (json.JSONDecodeError, TypeError) as exc:
                        raise RuntimeError(f"Specialist {route} returned invalid JSON") from exc
                    if (
                        not isinstance(content, dict)
                        or not isinstance(content.get("answer"), str)
                        or not content["answer"].strip()
                        or not isinstance(content.get("recommendations"), list)
                        or any(not isinstance(item, str) or not item.strip() for item in content["recommendations"])
                    ):
                        raise RuntimeError(f"Specialist {route} returned an invalid response")
                    responses.append({"route": route, "text": content["answer"], "recommendations": content["recommendations"]})
    return {"decision": decision, "responses": responses}
