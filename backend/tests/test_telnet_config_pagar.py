"""'#' di dalam running-config (sandi WiFi) tidak boleh memotong keluaran."""
import socket

from telnet_client import SimpleTelnet, TelnetCollector


class _Sock:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def settimeout(self, seconds):
        pass

    def sendall(self, data):
        pass

    def recv(self, size):
        if not self.chunks:
            raise socket.timeout
        return self.chunks.pop(0)


def _jalankan(command, chunks):
    tn = SimpleTelnet('olt-uji')
    tn.sock = _Sock(chunks)
    return TelnetCollector('olt-uji', 'u', 'p')._send_command(tn, command, timeout=1)


def test_pagar_di_isi_tidak_memotong():
    chunks = [b'show running-config pon-onu-mng x\r\n  key abc#', b'def\r\n  reboot#\r\n  wan 1\r\nZXAN#']
    out = _jalankan('show running-config pon-onu-mng x', chunks)
    assert out == '  key abc#def\n  reboot#\n  wan 1'


def test_perintah_lain_tetap_seperti_semula():
    out = _jalankan('show card', [b'show card\r\nisi\r\nZXAN#'])
    assert out == 'isi'
