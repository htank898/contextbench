"""Who may sign in. Accounts are kept in a dict of name to record."""


def add_account(accounts: dict, name: str) -> None:
    accounts[name] = {"name": name}
