"""
Osobny plik z definicją kont użytkowników systemu TDC.

Każdy użytkownik ma pełne uprawnienia sterowania urządzeniem oraz własny
podkatalog na pliki pomiarowe (wewnątrz `storage.output_dir` z config.json).
Wszyscy zalogowani użytkownicy widzą wszystkie sesje pomiarowe i bieżący stan sprzętu.

Aby zmienić loginy lub hasła, edytuj poniższą listę USERS i zrestartuj server.py.
"""

import hmac
from typing import Dict, List, Optional

USERS: List[Dict[str, str]] = [
    {
        "username": "operator1",
        "password": "tdc-password-1",
        "display_name": "Operator 1",
        "folder": "operator1",
    },
    {
        "username": "operator2",
        "password": "tdc-password-2",
        "display_name": "Operator 2",
        "folder": "operator2",
    },
    {
        "username": "operator3",
        "password": "tdc-password-3",
        "display_name": "Operator 3",
        "folder": "operator3",
    },
]


def _users_by_name() -> Dict[str, Dict[str, str]]:
    return {u["username"]: u for u in USERS}


def get_user(username: str) -> Optional[Dict[str, str]]:
    """Zwraca bezpieczny słownik użytkownika (bez hasła) lub None."""
    user = _users_by_name().get(username)
    if not user:
        return None
    return {
        "username": user["username"],
        "display_name": user.get("display_name", user["username"]),
        "folder": user.get("folder", user["username"]),
    }


def verify_credentials(username: str, password: str) -> Optional[Dict[str, str]]:
    """Weryfikuje login i hasło w stałym czasie. Zwraca profil użytkownika lub None."""
    if not username or not isinstance(password, str):
        return None
    user = _users_by_name().get(username)
    if not user:
        return None
    if hmac.compare_digest(user["password"], password):
        return get_user(username)
    return None


def list_usernames() -> List[str]:
    """Zwraca listę wszystkich zdefiniowanych loginów."""
    return [u["username"] for u in USERS]
