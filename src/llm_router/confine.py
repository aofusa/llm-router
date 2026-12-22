"""CLI を起動する直前に自分自身を制限する起動役。root も追加のパッケージも要らない(Linux 専用)。

    python -I -S confine.py <指示ファイル> <プログラム> [引数...]

- Landlock: 許可した場所のほかは、読み書きも実行もできなくする。外のプロセスの環境変数やメモリも読めなくなる。
- seccomp: Landlock で止められない抜け道(Unix ソケットの先にいる OS のサービスや、ほかの利用者の端末など)をふさぐ。
- no_new_privs: sudo などで権限を得られなくする。

制限は子プロセスにも引き継がれ、外せない。環境変数と許可する場所は、ほかの利用者にも見える引数ではなく、
サーバだけが読めるファイルで受け取り、読んだらすぐ消す。標準ライブラリだけを使う。
"""

import ctypes
import errno
import json
import os
import platform
import struct
import sys

# これより古いと、フォルダをまたぐ移動ができず CLI が正しく動かない
MIN_ABI = 2
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_EXECUTE, _WRITE_FILE, _READ_FILE, _READ_DIR, _TRUNCATE = 1, 2, 4, 8, 1 << 14
_READ = _EXECUTE | _READ_FILE | _READ_DIR
_ON_FILE = _EXECUTE | _WRITE_FILE | _READ_FILE | _TRUNCATE
_SCOPE_ABSTRACT_UNIX_SOCKET, _SCOPE_SIGNAL = 1, 2

# socket, ptrace, process_vm_readv, process_vm_writev, truncate, add_key, request_key, keyctl
_SYSCALLS = {
    "x86_64": (0xC000003E, 41, (101, 310, 311, 248, 249, 250), 76),
    "aarch64": (0xC00000B7, 198, (117, 270, 271, 217, 218, 219), 45),
}
_IO_URING_SETUP, _PIDFD_GETFD = 425, 438

_libc = ctypes.CDLL(None, use_errno=True)


def _syscall(number: int, *args: object) -> int:
    done = _libc.syscall(ctypes.c_long(number), *(ctypes.c_long(a) if isinstance(a, int) else a for a in args))
    if done < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return int(done)


def landlock_abi() -> int:
    """使える Landlock の版。使えなければ 0。"""
    if sys.platform != "linux" or platform.machine() not in _SYSCALLS:
        return 0
    try:
        return _syscall(_CREATE_RULESET, None, 0, 1)
    except OSError:
        return 0


def ruleset(abi: int) -> tuple[int, bytes]:
    """この版で制限できるファイル操作と、カーネルに渡す指定。"""
    handled = (1 << 14) - 1 if abi == 2 else (1 << 15) - 1
    if abi < 6:
        return handled, struct.pack("=Q", handled)
    # 外のプロセスへの信号も止める
    return handled, struct.pack("=QQQ", handled, 0, _SCOPE_ABSTRACT_UNIX_SOCKET | _SCOPE_SIGNAL)


def _no_new_privs() -> None:
    if _libc.prctl(38, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "no_new_privs")


def restrict_files(abi: int, read: list[str], write: list[str]) -> None:
    handled, attr = ruleset(abi)
    rules = _syscall(_CREATE_RULESET, ctypes.create_string_buffer(attr, len(attr)), len(attr), 0)
    try:
        for paths, rights in ((read, _READ), (write, handled)):
            for path in paths:
                try:
                    fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
                except OSError:
                    continue  # この OS にない場所
                try:
                    allowed = rights & handled if os.path.isdir(path) else rights & handled & _ON_FILE
                    _syscall(_ADD_RULE, rules, 1, ctypes.create_string_buffer(struct.pack("=Qi", allowed, fd), 12), 0)
                finally:
                    os.close(fd)
        _no_new_privs()
        _syscall(_RESTRICT_SELF, rules, 0)
    finally:
        os.close(rules)


def restrict_syscalls(abi: int) -> None:
    arch, socket, others, truncate = _SYSCALLS[platform.machine()]
    load, equal, at_least, give = 0x20, 0x15, 0x35, 0x06
    allow, deny = 0x7FFF0000, 0x00050000 | errno.EPERM
    code = [(load, 0, 0, 4), (equal, 1, 0, arch), (give, 0, 0, deny), (load, 0, 0, 0)]
    if arch == 0xC000003E:
        code += [(at_least, 0, 1, 0x40000000), (give, 0, 0, deny)]  # x32 の呼び出し番号
    # ないものとして扱わせ、普通の入出力に切り替えさせる
    code += [(equal, 0, 1, _IO_URING_SETUP), (give, 0, 0, 0x00050000 | errno.ENOSYS)]
    # 版 2 の Landlock は、パスを指定してファイルを空にする操作を止められない
    for number in (*others, _PIDFD_GETFD, *((truncate,) if abi < 3 else ())):
        code += [(equal, 0, 1, number), (give, 0, 0, deny)]
    # Unix ソケットを作れなくする。親子の間で使う socketpair は使える
    code += [(equal, 0, 3, socket), (load, 0, 0, 16), (equal, 0, 1, 1), (give, 0, 0, deny), (give, 0, 0, allow)]
    body = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *c) for c in code))
    program = ctypes.create_string_buffer(struct.pack("@HP", len(code), ctypes.addressof(body)))
    _no_new_privs()
    if _libc.prctl(22, 2, program, 0, 0):
        raise OSError(ctypes.get_errno(), "seccomp")


def confine(read: list[str], write: list[str], max_abi: int = 99) -> None:
    abi = min(landlock_abi(), max_abi)
    if abi < MIN_ABI:
        raise OSError(errno.ENOSYS, "Landlock is not available (needs Linux 5.19 or later with Landlock enabled)")
    if os.isatty(0):
        write = [*write, os.ttyname(0)]  # 端末は自分のものだけ
    restrict_files(abi, read, write)
    restrict_syscalls(abi)


def main() -> None:
    spec_path, program, *args = sys.argv[1:]
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)
    os.unlink(spec_path)
    os.closerange(3, 1024)
    try:
        if spec["confine"]:
            confine(spec["read"], spec["write"], spec.get("max_abi", 99))
        os.execvpe(program, [program, *args], spec["env"])
    except OSError as exc:
        print(f"{program}: {exc}", file=sys.stderr)
        sys.exit(126)


if __name__ == "__main__":
    main()
