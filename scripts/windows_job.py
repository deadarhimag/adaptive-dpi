"""Изолированная Windows Job для одной ограниченной по времени попытки Gradle."""

from contextlib import ExitStack
import ctypes as c
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID, LPWSTR, WORD
import msvcrt
import os
import subprocess
from time import monotonic, sleep


kernel = c.WinDLL("kernel32", use_last_error=True)
SIZE = c.c_size_t
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x20002
PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x2000D
EXTENDED_STARTUPINFO_PRESENT = 0x80000
CREATE_UNICODE_ENVIRONMENT = 0x400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectBasicAccountingInformation = 1
JobObjectBasicProcessIdList = 3
JobObjectExtendedLimitInformation = 9
SYNCHRONIZE = 0x100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class StartupInfoEx(c.Structure):
    _fields_ = [("cb", DWORD), ("reserved", LPWSTR), ("desktop", LPWSTR), ("title", LPWSTR),
                ("positionSizeCountFill", DWORD * 7), ("flags", DWORD), ("show", WORD),
                ("reservedSize", WORD), ("reservedData", LPVOID), ("stdin", HANDLE),
                ("stdout", HANDLE), ("stderr", HANDLE), ("attributes", LPVOID)]


class ProcessInfo(c.Structure):
    _fields_ = [("process", HANDLE), ("thread", HANDLE), ("pid", DWORD), ("tid", DWORD)]


class BasicLimits(c.Structure):
    _fields_ = [("times", c.c_int64 * 2), ("flags", DWORD), ("workingSet", SIZE * 2),
                ("activeLimit", DWORD), ("affinity", SIZE), ("priority", DWORD), ("scheduling", DWORD)]


class ExtendedLimits(c.Structure):
    _fields_ = [("basic", BasicLimits), ("io", c.c_uint64 * 6), ("memory", SIZE * 4)]


class Accounting(c.Structure):
    _fields_ = [("times", c.c_int64 * 4), ("faults", DWORD), ("total", DWORD),
                ("active", DWORD), ("terminated", DWORD)]


def api(name, result, *args):
    function = getattr(kernel, name)
    function.argtypes, function.restype = args, result
    return function


create_job = api("CreateJobObjectW", HANDLE, LPVOID, LPCWSTR)
set_job = api("SetInformationJobObject", BOOL, HANDLE, DWORD, LPVOID, DWORD)
query_job = api("QueryInformationJobObject", BOOL, HANDLE, DWORD, LPVOID, DWORD, LPVOID)
terminate_job = api("TerminateJobObject", BOOL, HANDLE, DWORD)
init_list = api("InitializeProcThreadAttributeList", BOOL, LPVOID, DWORD, DWORD, c.POINTER(SIZE))
set_attribute = api("UpdateProcThreadAttribute", BOOL, LPVOID, DWORD, SIZE, LPVOID, SIZE, LPVOID, LPVOID)
delete_list = api("DeleteProcThreadAttributeList", None, LPVOID)
create_process = api("CreateProcessW", BOOL, LPCWSTR, LPWSTR, LPVOID, LPVOID, BOOL, DWORD,
                     LPVOID, LPCWSTR, c.POINTER(StartupInfoEx), c.POINTER(ProcessInfo))
wait_one = api("WaitForSingleObject", DWORD, HANDLE, DWORD)
exit_code = api("GetExitCodeProcess", BOOL, HANDLE, c.POINTER(DWORD))
close = api("CloseHandle", BOOL, HANDLE)
open_process = api("OpenProcess", HANDLE, DWORD, BOOL, DWORD)
in_job = api("IsProcessInJob", BOOL, HANDLE, HANDLE, c.POINTER(BOOL))
process_times = api("GetProcessTimes", BOOL, HANDLE, LPVOID, LPVOID, LPVOID, LPVOID)


def checked(result):
    if not result:
        raise c.WinError(c.get_last_error())
    return result


def inherited(stream, stack):
    fd = os.dup(stream.fileno())
    stack.callback(os.close, fd)
    handle = msvcrt.get_osfhandle(fd)
    os.set_handle_inheritable(handle, True)
    return handle


class JobProcess:
    def __init__(self, stack, command, cwd, env, stdout):
        self.command = command
        self.returncode = None
        self.cancellation = None
        self.job = checked(create_job(None, None))
        stack.callback(close, self.job)
        limits = ExtendedLimits()
        limits.basic.flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        checked(set_job(self.job, JobObjectExtendedLimitInformation, c.byref(limits), c.sizeof(limits)))

        # Ядро назначает Job при создании, до выполнения кода обёртки. Наследуются
        # только NUL и журнал. Дескриптор самой Job остаётся у раннера.
        with ExitStack() as scratch:
            size = SIZE()
            init_list(None, 2, 0, c.byref(size))
            if not size.value:
                raise c.WinError(c.get_last_error())
            attrs = c.create_string_buffer(size.value)
            checked(init_list(attrs, 2, 0, c.byref(size)))
            scratch.callback(delete_list, attrs)
            stdin = inherited(scratch.enter_context(open(os.devnull, "rb")), scratch)
            output = inherited(stdout, scratch)
            handles = (HANDLE * 2)(stdin, output)
            jobs = (HANDLE * 1)(self.job)
            for key, values in ((PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handles),
                                (PROC_THREAD_ATTRIBUTE_JOB_LIST, jobs)):
                checked(set_attribute(attrs, 0, key, values, c.sizeof(values), None, None))
            si = StartupInfoEx(cb=c.sizeof(StartupInfoEx), flags=subprocess.STARTF_USESTDHANDLES,
                               stdin=stdin, stdout=output, stderr=output, attributes=c.addressof(attrs))
            pi = ProcessInfo()
            line = c.create_unicode_buffer(subprocess.list2cmdline(command))
            block = c.create_unicode_buffer("\0".join(f"{k}={env[k]}" for k in sorted(env, key=str.upper)) + "\0")
            flags = EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | subprocess.CREATE_NEW_PROCESS_GROUP
            checked(create_process(None, line, None, None, True, flags, block, str(cwd), c.byref(si), c.byref(pi)))
            self.handle = pi.process
            self.pid = pi.pid
            stack.callback(close, self.handle)
            close(pi.thread)

    def accounting(self):
        info = Accounting()
        checked(query_job(self.job, JobObjectBasicAccountingInformation, c.byref(info), c.sizeof(info), None))
        return info

    def wait_handle(self, handle, end, timeout):
        result = wait_one(handle, max(0, int((end - monotonic()) * 1000)))
        if result == 258:  # WAIT_TIMEOUT
            raise subprocess.TimeoutExpired(self.command, timeout)
        if result:
            raise c.WinError(c.get_last_error())

    def wait(self, timeout):
        end = monotonic() + timeout
        self.wait_handle(self.handle, end, timeout)
        code = DWORD()
        checked(exit_code(self.handle, c.byref(code)))
        self.returncode = code.value
        # Лидер мог выйти раньше остальных. У пустой Job нет источника новых потомков.
        while self.accounting().active:
            remaining = end - monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(self.command, timeout)
            sleep(min(0.01, remaining))
        return self.returncode

    def members(self, stack, before):
        # Нулевой счётчик active возможен до сигнала на дескрипторе JVM.
        # Закрепляем именно процессы нашей Job до запроса отмены.
        class ProcessList(c.Structure):
            _fields_ = [("assigned", DWORD), ("listed", DWORD), ("ids", SIZE * max(1, before.active))]

        processes = ProcessList()
        checked(query_job(self.job, JobObjectBasicProcessIdList, c.byref(processes), c.sizeof(processes), None))
        if processes.assigned != before.active or processes.listed != before.active:
            raise OSError("job membership changed before cancellation")
        members = []
        for pid in processes.ids[:processes.listed]:
            handle = checked(open_process(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid))
            stack.callback(close, handle)
            owned = BOOL()
            checked(in_job(handle, self.job, c.byref(owned)))
            if not owned.value:
                raise OSError("process no longer belongs to this job")
            created, exited, kernel_time, user_time = (c.c_uint64() for _ in range(4))
            checked(process_times(handle, c.byref(created), c.byref(exited), c.byref(kernel_time), c.byref(user_time)))
            state = {"pid": pid, "createdFileTime": created.value, "signalled": False}
            self.cancellation["members"].append(state)
            members.append((handle, state))
        return members

    def cancel_job(self):
        self.cancellation = {"method": "TerminateJobObject", "leaderPid": self.pid,
                             "confirmed": False, "members": []}
        try:
            with ExitStack() as stack:
                try:
                    before = self.accounting()
                    members = self.members(stack, before)
                finally:
                    # Даже при ошибке снимка останавливаем только собственную Job.
                    checked(terminate_job(self.job, 1))
                    self.cancellation["terminationRequested"] = True
                    # Даже при отказе чтения Job у нас остаётся дескриптор лидера.
                    end = monotonic() + 10
                    self.wait(timeout=10)
                for handle, state in members:
                    self.wait_handle(handle, end, 10)
                    state["signalled"] = True
                after = self.accounting()
                self.cancellation.update(activeProcesses=after.active, totalBefore=before.total, totalAfter=after.total)
                if after.active or after.total != before.total:
                    raise OSError("job membership changed during cancellation")
        except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            self.cancellation.update(error=type(error).__name__, winerror=getattr(error, "winerror", None),
                                     problem=str(error))
            raise
        self.cancellation["confirmed"] = True
        return True
