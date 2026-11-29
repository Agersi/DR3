"""SSH helper for the byagersi.com VPS.

Auth: SSH key at tools/keys/dr3_vps_ed25519.key when present (S1, 2026-11-28),
otherwise falls back to the password from .env with a warning. The server's
host key is pinned in tools/keys/vps_known_hosts (created on first connect;
unknown or changed host keys are rejected). Never prints the password.

Usage:  python tools/vps.py "command" ["cmd2" ...]   (each runs, exit codes shown)
        python tools/vps.py --sudo "command"
        python tools/vps.py [--sudo] --run-script <script.sh> [ARG ...]
        python tools/vps.py --upload LOCAL_PATH REMOTE_PATH   (SFTP put)
"""
import os
import sys
import uuid

import paramiko

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY_PATH = os.path.join(ROOT, "tools", "keys", "dr3_vps_ed25519.key")
HOST_KEYS_PATH = os.path.join(ROOT, "tools", "keys", "vps_known_hosts")


def load_env():
    env = {}
    with open(os.path.join(ROOT, ".env"), encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


class Vps:
    def __init__(self):
        e = load_env()
        self.user, self.host = e["SSH_IP"].split("@")
        self.password = e["SSH_PW"]
        self.client = paramiko.SSHClient()
        pinned = os.path.exists(HOST_KEYS_PATH)
        if pinned:
            self.client.load_host_keys(HOST_KEYS_PATH)
            self.client.set_missing_host_key_policy(paramiko.RejectPolicy())
        else:
            self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        connect_kwargs = {"timeout": 30, "allow_agent": False, "look_for_keys": False}
        if os.path.exists(KEY_PATH):
            connect_kwargs["pkey"] = paramiko.Ed25519Key.from_private_key_file(KEY_PATH)
        else:
            print("vps.py: WARNING - no SSH key at %s; falling back to password auth" % KEY_PATH)
            connect_kwargs["password"] = self.password
        self.client.connect(self.host, username=self.user, **connect_kwargs)
        if not pinned:
            os.makedirs(os.path.dirname(HOST_KEYS_PATH), exist_ok=True)
            self.client.save_host_keys(HOST_KEYS_PATH)

    def run(self, cmd, timeout=120):
        stdin, stdout, stderr = self.client.exec_command(cmd, timeout=timeout)
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        rc = stdout.channel.recv_exit_status()
        return rc, out, err

    @staticmethod
    def _shell_wrap(cmd):
        # Wrap so sudo escalates the WHOLE command string (pipes, ; chains),
        # not just its first word.
        return "sh -c " + "'" + cmd.replace("'", "'\\''") + "'"

    def sudo(self, cmd, timeout=120):
        wrapped = self._shell_wrap(cmd)
        rc, out, err = self.run("sudo -n true", 30)
        if rc == 0:
            return self.run("sudo " + wrapped, timeout)
        chan = self.client.get_transport().open_session()
        chan.exec_command("sudo -S " + wrapped)
        chan.sendall((self.password + "\n").encode())
        chan.shutdown_write()
        out_b, err_b = b"", b""
        while not chan.exit_status_ready():
            if chan.recv_ready():
                out_b += chan.recv(65536)
            if chan.recv_stderr_ready():
                err_b += chan.recv_stderr(65536)
        rc = chan.recv_exit_status()
        return rc, out_b.decode("utf-8", "replace"), err_b.decode("utf-8", "replace")

    def run_script(self, local_path, script_args=(), timeout=300, use_sudo=False):
        """Upload a bash script to /tmp and execute it remotely.

        ``script_args`` are forwarded as positional arguments ($1, $2, ...) —
        each must be a single shell-safe word (no spaces). Each call uploads
        to its OWN unique path so concurrent vps.py invocations can never
        clobber each other's script."""
        arg_str = " ".join(script_args)
        remote = f"/tmp/dr3_remote_{uuid.uuid4().hex[:12]}.sh"
        with open(local_path, "rb") as f:
            data = f.read().replace(b"\r\n", b"\n")
        sftp = self.client.open_sftp()
        with sftp.open(remote, "wb") as rf:
            rf.write(data)
        try:
            if not use_sudo:
                return self.run(f"bash {remote} {arg_str}".rstrip(), timeout)
            rc, out, err = self.run("sudo -n true", 30)
            if rc == 0:
                return self.run(f"sudo bash {remote} {arg_str}".rstrip(), timeout)
            chan = self.client.get_transport().open_session()
            chan.exec_command(f"sudo -S bash {remote} {arg_str}".rstrip())
            chan.sendall((self.password + "\n").encode())
            chan.shutdown_write()
            out_b, err_b = b"", b""
            while not chan.exit_status_ready():
                if chan.recv_ready():
                    out_b += chan.recv(65536)
                if chan.recv_stderr_ready():
                    err_b += chan.recv_stderr(65536)
            rc = chan.recv_exit_status()
            return rc, out_b.decode("utf-8", "replace"), err_b.decode("utf-8", "replace")
        finally:
            try:
                sftp.remove(remote)
            except Exception:
                pass

    def close(self):
        self.client.close()


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        sys.exit(2)
    use_sudo = False
    if args[0] == "--sudo":
        use_sudo = True
        args = args[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    vps = Vps()
    try:
        if args[0] == "--run-script" and len(args) >= 2:
            rc, out, err = vps.run_script(args[1], script_args=tuple(args[2:]),
                                           use_sudo=use_sudo)
            print(out, end=(" " if out and not out.endswith("\n") else ""))
            if err.strip():
                print("[stderr]\n" + err, end=(" " if not err.endswith("\n") else ""))
            print(f"[exit {rc}]" if rc else "")
            return
        if args[0] == "--upload" and len(args) >= 3:
            local, remote = args[1], args[2]
            sftp = vps.client.open_sftp()
            try:
                st = sftp.stat(remote)
                print(f"[overwrite] {remote} exists ({st.st_size} bytes)")
            except IOError:
                pass
            with open(local, "rb") as f:
                sftp.putfo(f, remote)
            st = sftp.stat(remote)
            print(f"uploaded {local} -> {remote} ({st.st_size} bytes)")
            return
        for cmd in args:
            fn = vps.sudo if use_sudo else vps.run
            rc, out, err = fn(cmd)
            print(f"$ {cmd}\n{out}", end=(" " if out and not out.endswith("\n") else ""))
            if err.strip():
                print("[stderr]\n" + err, end=(" " if not err.endswith("\n") else ""))
            print(f"[exit {rc}]" if rc else "")
    finally:
        vps.close()


if __name__ == "__main__":
    main()
