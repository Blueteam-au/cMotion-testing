"""Operator connections to disposable guests, separate from the worker key."""


def admin_ssh(config, node, sudo=False):
    if node not in ("a", "b"):
        raise ValueError("expected lab host a or b")
    if config is None:
        if sudo:
            raise ValueError("--sudo requires --ssh-config")
        return []
    command = ["ssh", "-T", "-F", str(config), "-oBatchMode=yes", node]
    if sudo:
        command.extend(["sudo", "-n", "--"])
    return command
