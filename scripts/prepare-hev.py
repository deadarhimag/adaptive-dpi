"""Получает зафиксированные исходники HEV и готовит файлы Android-сборки."""

import argparse
from pathlib import Path
import shutil
import stat
import subprocess


ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".native"
HEV = CACHE / "hev"
REVISION = "fc3f90040b8d4b537341c96538669a9b2e35d514"
ORIGIN = "https://github.com/heiher/hev-socks5-tunnel.git"
COMPONENTS = {
    ".": ("hev-socks5-tunnel", REVISION),
    "src/core": ("hev-socks5-core", "f8c08a64482c22c48a971bde22ce47c113b4d7af"),
    "third-part/hev-task-system": ("hev-task-system", "ded55c412b3951bc7decb5cb3b9135701e762998"),
    "third-part/lwip": ("lwip", "8115cd6150ab32500db3d4d8bd8ad7ec6648534c"),
    "third-part/yaml": ("yaml", "0c82efd10dc67b9e7f159d2c7f5d1dc3c1b5bc11"),
}


def git(path, *arguments):
    return subprocess.check_output(["git", "--no-optional-locks", "-C", str(path), *arguments], text=True).strip()


def replace_at(text, before, after, count=1):
    if text.count(before) != count:
        raise SystemExit("Не найдено ожидаемое место для наблюдения за TUN в HEV.")
    return text.replace(before, after)


def check_path(path, *, directory=False):
    info = path.lstat()
    valid_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not valid_type(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise SystemExit("Нативный вход должен быть обычным файлом или каталогом.")


def verify_packaged_licenses(directory, names):
    for parent in (directory.parent.parent, directory.parent, directory):
        check_path(parent, directory=True)
    if {entry.name for entry in directory.parent.iterdir()} != {directory.name}:
        raise SystemExit("Лишний файл или каталог в assets HEV.")
    if {entry.name for entry in directory.iterdir()} != {f"{name}.txt" for name in names}:
        raise SystemExit("Состав лицензий assets HEV отличается от закреплённого.")
    for entry in directory.iterdir():
        check_path(entry)


def verify_upstream(source, revision, name, *, check):
    status_args = ["status", "--porcelain", "--ignore-submodules=none"]
    if check:
        status_args.extend(["--untracked-files=all", "--ignored=matching"])
        check_path(source, directory=True)
    if git(source, "rev-parse", "HEAD") != revision or git(source, *status_args):
        raise SystemExit(f"Неожиданные изменения в {name}.")
    if check and any(not line.startswith("H ") for line in git(source, "ls-files", "-v").splitlines()):
        raise SystemExit(f"Недопустимые флаги индекса в {name}.")


def generated_file(name, text, *, check):
    path = CACHE / name
    expected = text.encode("utf-8")
    if check:
        check_path(path)
    if path.is_file() and path.read_bytes() == expected:
        return
    if check:
        raise SystemExit("Подготовленный производный файл HEV отсутствует или изменён.")
    path.write_bytes(expected)


def repeated_origin_hooks(text, pairs):
    text = '#include "repeated-origin-hooks.h"\n' + text
    for anchor, call in pairs:
        text = replace_at(text, anchor, call + "\n" + anchor)
    return text


def generate_long_dial(*, check):
    # Debug Android.mk selects these copies; upstream cache and release sources stay pinned.
    header = '#include "long-dial-probe.h"\n'
    tcp = (HEV / "src/hev-socks5-session-tcp.c").read_text(encoding="utf-8")
    tcp = replace_at(tcp, "    self->pcb = pcb;", """    self->pcb = pcb;
#ifdef ADAPTIVE_TEST_HOOKS
    adaptive_long_dial_stamp(self, pcb);
#endif""")
    point = '    LOG_D ("%p socks5 session tcp destruct", self);'
    tcp = replace_at(tcp, point, """#ifdef ADAPTIVE_TEST_HOOKS
    adaptive_long_dial_retire(self);
#endif
""" + point)
    tcp = replace_at(tcp, "    self->pcb = NULL;", """#ifdef ADAPTIVE_TEST_HOOKS
    adaptive_long_dial_retire(self);
#endif
    self->pcb = NULL;""")
    generated_file("hev-socks5-session-tcp-debug.c", header + tcp, check=check)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="prepare exclusively from the installed upstream cache")
    mode.add_argument("--check", action="store_true", help="verify the cache and prepared files without writing")
    args = parser.parse_args()
    if not (args.offline or args.check):
        HEV.mkdir(parents=True, exist_ok=True)
        if not (HEV / ".git").exists():
            git(HEV, "init", "--quiet")
            git(HEV, "remote", "add", "origin", ORIGIN)
        if git(HEV, "remote", "get-url", "origin") != ORIGIN:
            raise SystemExit("Неожиданный origin у HEV.")
        if not (HEV / "Android.mk").exists():
            git(HEV, "fetch", "--depth=1", "origin", REVISION)
            git(HEV, "checkout", "--detach", REVISION)
        if git(HEV, "rev-parse", "HEAD") != REVISION:
            raise SystemExit("Кэш HEV содержит другую ревизию.")
        git(HEV, "diff", "--exit-code", "HEAD", "--", ".gitmodules")
        git(HEV, "submodule", "sync")
        git(HEV, "submodule", "update", "--init", "--checkout", "--depth=1")

    if not (HEV / ".git").exists() or git(HEV, "remote", "get-url", "origin") != ORIGIN:
        raise SystemExit("Нужен локальный Git-кэш закреплённого публичного HEV.")
    licenses = CACHE / "assets" / "native-licenses"
    if args.check:
        verify_packaged_licenses(licenses, (name for name, _ in COMPONENTS.values()))
    else:
        licenses.mkdir(parents=True, exist_ok=True)
    for relative, (name, revision) in COMPONENTS.items():
        source = HEV / relative
        verify_upstream(source, revision, name, check=args.check)
        notice = licenses / f"{name}.txt"
        if args.check:
            if not notice.is_file() or notice.read_bytes() != (source / "LICENSE").read_bytes():
                raise SystemExit(f"Отсутствует или изменена лицензия {name}.")
        else:
            shutil.copyfile(source / "LICENSE", notice)

    # JNI читает счётчики одновременно с обновлением в рабочем цикле HEV.
    native = HEV / "src" / "hev-socks5-tunnel.c"
    text = native.read_text(encoding="utf-8")
    for counter in ("tx_packets", "rx_packets", "tx_bytes", "rx_bytes"):
        declaration = f"static size_t stat_{counter};"
        if text.count(declaration) != 1:
            raise SystemExit("Расположение счётчиков HEV изменилось.")
        text = text.replace(declaration, f"static _Atomic size_t stat_{counter};")
    text = '#include "transport-diagnostics.h"\n' + replace_at(
        text, "    s = hev_tunnel_write (tun_fd, p);\n    if (s <= 0) {",
        "    s = hev_tunnel_write (tun_fd, p);\n    if (s <= 0) {\n"
        "        adaptive_transport_fault (ADAPTIVE_TUN_WRITE, (int)s, s < 0 ? errno : 0);",
    )
    generated_file("hev-socks5-tunnel-atomic.c", text, check=args.check)
    generated_file("repeated-origin-tunnel.c", repeated_origin_hooks(text, (
        ("    hev_socks5_session_set_task (HEV_SOCKS5_SESSION (udp), task);",
         "    probe_udp_pcb (udp, &pcb->remote_ip, pcb->remote_port, addr, port);"),
        ("    hev_socks5_session_set_task (HEV_SOCKS5_SESSION (tcp), task);",
         "    probe_tcp_pcb (tcp, &pcb->remote_ip, pcb->remote_port, &pcb->local_ip, pcb->local_port);"),
        ("    hev_object_unref (HEV_OBJECT (s));", "    probe_retire (s);"),
    )), check=args.check)
    for filename, anchor, call in (
        ("hev-socks5-session-udp.c", "    self->frames++;",
         "    probe_udp_frame (self, addr, port, &pcb->local_ip, pcb->local_port);"),
        ("hev-socks5-session.c", "    if (srv->user && srv->pass) {",
         "    probe_connected (self, HEV_SOCKS5 (self)->fd);"),
    ):
        source = (HEV / "src" / filename).read_text(encoding="utf-8")
        source = repeated_origin_hooks(source, ((anchor, call),))
        if filename == "hev-socks5-session.c":
            source = '#include "long-dial-probe.h"\n' + replace_at(source, anchor, """#ifdef ADAPTIVE_TEST_HOOKS
    if (HEV_SOCKS5 (self)->type == HEV_SOCKS5_TYPE_TCP && !srv->fastopen)
        adaptive_long_dial_offer(self, HEV_SOCKS5 (self)->fd);
#endif
""" + anchor)
        generated_file("repeated-origin-" + filename, source, check=args.check)

    # -1 — errno от read/readv. -2 возвращает yielder при остановке цикла.
    text = (HEV / "src" / "hev-tunnel-linux.c").read_text(encoding="utf-8")
    for call in (
        "    s = hev_task_io_read (fd, buf->payload, buf->len, yielder, yielder_data);",
        "    s = hev_task_io_readv (fd, iov, iovc, yielder, yielder_data);",
    ):
        text = replace_at(text, call, call + "\n    if (s <= 0)\n"
                          "        adaptive_transport_fault (ADAPTIVE_TUN_READ, (int)s, s == -1 ? errno : 0);")
    # Feed the header prefix before HEV can discard or route a successfully read packet.
    for anchor, observed in (
        ("    buf->tot_len = s;\n    buf->len = s;",
         "    adaptive_tun_scope_packet (buf->payload, s, s);"),
        ("    s -= tun_vnet_hdr_sz;",
         "    adaptive_tun_scope_packet (buf->payload, s, s < mtu ? s : mtu);"),
        ("    if (s <= tun_vnet_hdr_sz) {",
         "        if (s > 0) adaptive_tun_scope_packet (NULL, 0, 0);"),
        # Keep the original unbraced if and its return adjacent in debug builds.
        ("        tun_rbuf = pbuf_alloc (PBUF_RAW, VNET_BUF_SIZE - mtu, PBUF_RAM);",
         "        if (!tun_rbuf) adaptive_tun_scope_packet (NULL, 0, 0);"),
    ):
        text = replace_at(text, anchor, anchor + "\n#ifdef ADAPTIVE_TEST_HOOKS\n"
                          + observed + "\n#endif")
    text = replace_at(text, "    if (!buf)\n        return NULL;",
                      "    if (!buf) {\n        adaptive_transport_fault (ADAPTIVE_TUN_BUFFER, -1, 0);\n"
                      "        return NULL;\n    }", count=2)
    generated_file("hev-tunnel-linux-diagnostic.c", '#include "transport-diagnostics.h"\n' + text, check=args.check)
    generate_long_dial(check=args.check)
    print(f"HEV и четыре компонента проверены, ревизия {REVISION}.")


if __name__ == "__main__":
    main()
