"""
Lista de modelos de IA de cada provedor, para o menu das Preferências.

A lista vem do próprio provedor, então modelos novos aparecem sem precisar
atualizar o app. O modelo recomendado (opção "Automático") é escolhido por
regra, não por nome fixo: quando sair um Flash-Lite mais novo, passa a ser ele.

Não depende de GTK.
"""

import re
from typing import Any, Dict, List, Tuple

# Validade da lista guardada, em segundos
REFRESH_INTERVAL = 24 * 60 * 60

# Usados só enquanto a lista do provedor não foi baixada
FALLBACK_MODELS: Dict[str, List[str]] = {
    "gemini": ["gemini-3.5-flash-lite"],
    "openrouter": ["openrouter/free"],
    "maritaca": ["S5-nano", "S5"],
}

# Desativados pelo provedor (a API responde 404), caso ainda venham na lista
RETIRED_MODELS = {"s5-free"}

# Modelos que respondem ao mesmo endpoint, mas não servem para revisar texto
_GEMINI_EXCLUDED = (
    "image", "tts", "audio", "live", "embedding", "computer-use",
    "robotics", "transcri", "translate", "decision", "omni",
)


def recommended_model(provider: str, models: List[str]) -> str:
    """Modelo da opção "Automático": o Flash-Lite estável mais novo no Gemini,
    o S-nano mais novo na Maritaca e o roteador gratuito no OpenRouter."""
    fallback = FALLBACK_MODELS.get(provider, [""])[0]
    pattern = {
        "gemini": r"gemini-(\d+(?:\.\d+)*)-flash-lite",
        "maritaca": r"s(\d+(?:\.\d+)*)-nano",
    }.get(provider)
    if pattern is None:
        return fallback
    found = [
        (_version(match.group(1)), model)
        for model in models
        if (match := re.fullmatch(pattern, model, re.IGNORECASE))
    ]
    return max(found)[1] if found else fallback


def is_maritaca_s5(model: str) -> bool:
    """Família S5 em diante: raciocina e só aceita a temperatura padrão."""
    return re.match(r"s\d", model.strip(), re.IGNORECASE) is not None


def fetch_models(provider: str, api_key: str, timeout: int = 15) -> List[str]:
    """Baixa a lista do provedor. Lança exceção se não conseguir."""
    if provider == "gemini":
        ids = _fetch_gemini(api_key, timeout)
    elif provider == "openrouter":
        ids = _fetch_openrouter(api_key, timeout)
    elif provider == "maritaca":
        data = _get_json(
            "https://chat.maritaca.ai/api/models",
            {"Authorization": f"Bearer {api_key}"}, timeout,
        )
        ids = sorted(
            (m["id"] for m in _items(data, "data") if m.get("id")),
            key=lambda m: (not is_maritaca_s5(m), m.lower()),
        )
    else:
        ids = []

    # Sem repetidos, mantendo a ordem
    ids = [m for m in dict.fromkeys(ids) if m.lower() not in RETIRED_MODELS]
    if not ids:
        raise ValueError(f"{provider}: lista de modelos vazia")
    # Recomendado no topo. O openrouter/free é um roteador e pode não vir na
    # lista; nos outros, só entra o que o provedor informou.
    top = recommended_model(provider, ids)
    if top in ids or provider == "openrouter":
        ids = [top] + [model for model in ids if model != top]
    return ids


def _fetch_gemini(api_key: str, timeout: int) -> List[str]:
    ids: List[str] = []
    params: Dict[str, Any] = {"pageSize": 1000}
    for _page in range(5):
        data = _get_json(
            "https://generativelanguage.googleapis.com/v1beta/models",
            {"x-goog-api-key": api_key}, timeout, params,
        )
        for model in _items(data, "models"):
            name = str(model.get("name", "")).split("/")[-1]
            if (
                name.startswith("gemini-")
                and "generateContent" in (model.get("supportedGenerationMethods") or [])
                and not any(word in name for word in _GEMINI_EXCLUDED)
            ):
                ids.append(name)
        token = data.get("nextPageToken")
        if not token:
            break
        params["pageToken"] = token
    # Mais novos primeiro; nomes sem versão (ex.: "-latest") no fim
    return sorted(sorted(ids), key=_version_of, reverse=True)


def _fetch_openrouter(api_key: str, timeout: int) -> List[str]:
    # Com chave, só os modelos permitidos pelas preferências da conta
    path, headers = "models", {}
    if api_key:
        path, headers = "models/user", {"Authorization": f"Bearer {api_key}"}
    data = _get_json(f"https://openrouter.ai/api/v1/{path}", headers, timeout)
    ids = []
    for model in _items(data, "data"):
        outputs = (model.get("architecture") or {}).get("output_modalities") or ["text"]
        if model.get("id") and outputs == ["text"]:
            ids.append(model["id"])
    # Gratuitos primeiro
    return sorted(ids, key=lambda m: (not m.endswith(":free"), m))


def _get_json(url: str, headers: Dict[str, str], timeout: int, params=None) -> Dict[str, Any]:
    import requests  # sob demanda: roda em thread, fora da abertura do app

    response = requests.get(url, headers=headers, params=params, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    return data if isinstance(data, dict) else {}


def _items(data: Dict[str, Any], key: str) -> List[Dict[str, Any]]:
    return [item for item in data.get(key) or [] if isinstance(item, dict)]


def _version(text: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _version_of(model: str) -> Tuple[int, ...]:
    match = re.match(r"(?:gemini-|s)(\d+(?:\.\d+)*)", model, re.IGNORECASE)
    return _version(match.group(1)) if match else ()
