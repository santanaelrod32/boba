"""Secrets live in the OS keychain (Windows Credential Manager, macOS Keychain,
Linux Secret Service). Never in files, never in logs."""
import getpass

SERVICE = "betting-tips-monitor"

def _kr():
    import keyring
    return keyring

def get(name):
    return _kr().get_password(SERVICE, name)

def put(name, value):
    _kr().set_password(SERVICE, name, value)

def delete(name):
    kr = _kr()
    try:
        kr.delete_password(SERVICE, name)
    except kr.errors.PasswordDeleteError:
        pass

HASH_RE = r"^[0-9a-f]{32}$"

def ask_api_keys(read=input, read_secret=getpass.getpass, tries=3):
    """Asks until api_id is digits and api_hash is 32 hex characters. Returns (api_id, api_hash)."""
    import re
    for _ in range(tries):
        api_id = read("api_id (только цифры): ").strip()
        if not api_id.isdigit():
            print("  В api_id должны быть только цифры. Скопируй число из поля «App api_id».")
            continue
        api_hash = read_secret("api_hash (ввод скрыт; вставь правой кнопкой мыши и нажми Enter): ").strip().lower()
        if not re.match(HASH_RE, api_hash):
            print(f"  Длина введённого api_hash: {len(api_hash)}. Должно быть 32 символа (0–9, a–f).")
            print("  Если Ctrl+V не сработал, попробуй правую кнопку мыши или Ctrl+Shift+V.")
            continue
        return api_id, api_hash
    raise SystemExit("Ключи не сохранены. Чтобы попробовать ещё раз, выполни: python monitor.py setup")

def setup_interactive():
    print("Получить api_id и api_hash можно на https://my.telegram.org в разделе API development tools.")
    api_id, api_hash = ask_api_keys()
    put("api_id", api_id)
    put("api_hash", api_hash)
    delete("session")  # a session made with other keys must not be reused
    print("Ключи сохранены в хранилище учётных данных.")
