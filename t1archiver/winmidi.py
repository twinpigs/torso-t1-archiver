import ctypes, time, threading
from ctypes import wintypes

winmm = ctypes.WinDLL('winmm')
MAXPNAMELEN = 32
CALLBACK_FUNCTION = 0x00030000
MIM_DATA = 0x3C3
MIM_LONGDATA = 0x3C4

class MIDIINCAPSW(ctypes.Structure):
    _fields_ = [('wMid', wintypes.WORD), ('wPid', wintypes.WORD),
                ('vDriverVersion', wintypes.UINT), ('szPname', wintypes.WCHAR * MAXPNAMELEN),
                ('wTechnology', wintypes.WORD), ('wReserved1', wintypes.WORD),
                ('dwSupport', wintypes.DWORD)]

class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [('wMid', wintypes.WORD), ('wPid', wintypes.WORD),
                ('vDriverVersion', wintypes.UINT), ('szPname', wintypes.WCHAR * MAXPNAMELEN),
                ('wTechnology', wintypes.WORD), ('wVoices', wintypes.WORD),
                ('wNotes', wintypes.WORD), ('wChannelMask', wintypes.WORD),
                ('dwSupport', wintypes.DWORD)]

winmm.midiInGetNumDevs.restype = wintypes.UINT
winmm.midiOutGetNumDevs.restype = wintypes.UINT
winmm.midiInGetDevCapsW.argtypes = [wintypes.UINT, ctypes.POINTER(MIDIINCAPSW), wintypes.UINT]
winmm.midiInGetDevCapsW.restype = wintypes.UINT
winmm.midiOutGetDevCapsW.argtypes = [wintypes.UINT, ctypes.POINTER(MIDIOUTCAPSW), wintypes.UINT]
winmm.midiOutGetDevCapsW.restype = wintypes.UINT

def list_ports():
    ins, outs = [], []
    for i in range(winmm.midiInGetNumDevs()):
        c = MIDIINCAPSW(); winmm.midiInGetDevCapsW(i, ctypes.byref(c), ctypes.sizeof(c)); ins.append((i, c.szPname))
    for i in range(winmm.midiOutGetNumDevs()):
        c = MIDIOUTCAPSW(); winmm.midiOutGetDevCapsW(i, ctypes.byref(c), ctypes.sizeof(c)); outs.append((i, c.szPname))
    return ins, outs

def find(name='T-1'):
    ins, outs = list_ports()
    i = next((i for i, n in ins if name.lower() in n.lower()), None)
    o = next((i for i, n in outs if name.lower() in n.lower()), None)
    return i, o

class MidiOut:
    def __init__(self, dev_id):
        self.h = wintypes.HANDLE()
        winmm.midiOutOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
        winmm.midiOutOpen.restype = wintypes.UINT
        r = winmm.midiOutOpen(ctypes.byref(self.h), dev_id, None, 0, 0)
        if r: raise RuntimeError(f'midiOutOpen rc={r}')
        winmm.midiOutShortMsg.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        winmm.midiOutShortMsg.restype = wintypes.UINT
    def send(self, status, d1=0, d2=0):
        msg = status | (d1 << 8) | (d2 << 16)
        r = winmm.midiOutShortMsg(self.h, msg)
        if r: raise RuntimeError(f'midiOutShortMsg rc={r}')
    def close(self):
        winmm.midiOutClose.argtypes = [wintypes.HANDLE]
        winmm.midiOutClose.restype = wintypes.UINT
        winmm.midiOutClose(self.h)

class MidiIn:
    def __init__(self, dev_id, callback=None):
        self.events = []
        self.lock = threading.Lock()
        self._cb_type = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD)
        self._user_cb = callback
        self._cb = self._cb_type(self._on_msg)
        self.h = wintypes.HANDLE()
        winmm.midiInOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
        winmm.midiInOpen.restype = wintypes.UINT
        r = winmm.midiInOpen(ctypes.byref(self.h), dev_id, ctypes.cast(self._cb, ctypes.c_void_p), 0, CALLBACK_FUNCTION)
        if r: raise RuntimeError(f'midiInOpen rc={r}')
        self._started = False
    def _on_msg(self, h, msg, inst, p1, p2):
        if msg == MIM_DATA:
            st = p1 & 0xFF; d1 = (p1 >> 8) & 0xFF; d2 = (p1 >> 16) & 0xFF
            t = time.perf_counter()
            with self.lock:
                self.events.append((t, st, d1, d2, p2))
            if self._user_cb: self._user_cb(st, d1, d2, t)
    def start(self):
        winmm.midiInStart.argtypes = [wintypes.HANDLE]; winmm.midiInStart.restype = wintypes.UINT
        r = winmm.midiInStart(self.h)
        if r: raise RuntimeError(f'midiInStart rc={r}')
        self._started = True
    def stop(self):
        if not self._started: return
        winmm.midiInStop.argtypes = [wintypes.HANDLE]; winmm.midiInStop.restype = wintypes.UINT
        winmm.midiInReset.argtypes = [wintypes.HANDLE]; winmm.midiInReset.restype = wintypes.UINT
        winmm.midiInStop(self.h); winmm.midiInReset(self.h); self._started = False
    def close(self):
        self.stop()
        winmm.midiInClose.argtypes = [wintypes.HANDLE]; winmm.midiInClose.restype = wintypes.UINT
        winmm.midiInClose(self.h)
    def snapshot(self):
        with self.lock:
            return list(self.events)

if __name__ == '__main__':
    print(list_ports())
    print('T-1 in/out:', find())
