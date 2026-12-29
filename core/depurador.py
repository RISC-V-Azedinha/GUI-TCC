"""Depurador do SoC para a GUI.

Usa a camada Alvo do servidor do GDB do SoC (core/gdbserver.py, cópia de tools/gdbserver.py do repositório
RISC-V): os mesmos comandos que o GDB usa, pela porta serial que a GUI já tem aberta. Precisa do bitstream
v2.1 ou mais novo; com um bitstream antigo, detecta() devolve False e a GUI usa o protocolo antigo.

Também roda o próprio servidor do GDB dentro da GUI (ServidorGDB), para depurar o programa em C da aba de I/O
com o riscv-none-elf-gdb ou o VS Code.
"""

import socket
import threading

from PyQt5.QtCore import QThread, pyqtSignal

from core.gdbserver import (Alvo, ErroAlvo, Servidor, END_BOOT, N_HWBP, RSN_NONE, RSN_HALT, RSN_STEP,
                            RSN_BKP, RSN_EBREAK, RSN_RESET, RSN_WATCH)

__all__ = ["Alvo", "ErroAlvo", "END_BOOT", "N_HWBP", "detecta", "nome_motivo", "acesso_memoria",
           "nome_excecao", "CarregadorDepurador", "ServidorGDB",
           "RSN_BKP", "RSN_EBREAK", "RSN_WATCH"]

CMD_CLR_REGS = 0x0A
CSR_MCAUSE, CSR_MTVAL, CSR_MINSTRET = 0x342, 0x343, 0xB02

_MOTIVOS = {RSN_NONE: "rodando", RSN_HALT: "pausa", RSN_STEP: "passo", RSN_BKP: "breakpoint",
            RSN_EBREAK: "ebreak", RSN_RESET: "reset", RSN_WATCH: "watchpoint"}

_EXCECOES = {0: "instrução desalinhada", 1: "falha de acesso na busca", 2: "instrução ilegal", 3: "ebreak",
             4: "load desalinhado", 5: "falha de acesso no load", 6: "store desalinhado",
             7: "falha de acesso no store", 11: "ecall"}


def detecta(ser) -> bool:
    """True se o bitstream tem o depurador para o GDB (v2.1+): só ele responde ao STATUS.

    A placa precisa estar no modo depurador (RTS = depurador, sequência mágica enviada)."""
    antigo = ser.timeout
    ser.timeout = 0.2
    try:
        ser.reset_input_buffer()
        ser.write(bytes([0x16]))
        return len(ser.read(1)) == 1
    finally:
        ser.timeout = antigo


def nome_motivo(status: int) -> str:
    return _MOTIVOS.get(status & 0x0F, f"motivo {status:#04x}")


def nome_excecao(mcause: int) -> str:
    if mcause & 0x80000000:
        return f"interrupção {mcause & 0x7FFFFFFF}"
    return _EXCECOES.get(mcause, f"exceção {mcause}")


def _sx(valor: int, bits: int) -> int:
    return valor - (1 << bits) if valor & (1 << (bits - 1)) else valor


def acesso_memoria(instrucao: int, regs: list):
    """Endereço que um load ou store vai acessar com estes registradores (None se não for um)."""
    op = instrucao & 0x7F
    rs1 = regs[(instrucao >> 15) & 31]
    if op == 0x03:                                          # lb, lh, lw, lbu, lhu
        imm = _sx(instrucao >> 20, 12)
    elif op == 0x23:                                        # sb, sh, sw
        imm = _sx(((instrucao >> 25) << 5) | ((instrucao >> 7) & 31), 12)
    else:
        return None
    return (rs1 + imm) & 0xFFFFFFFC


class CarregadorDepurador(QThread):
    """Grava o programa direto na RAM pelo depurador e deixa o núcleo parado no começo dele.

    Mesmos sinais do FPGALoader (o envio pelo bootloader), que continua sendo usado com bitstreams antigos."""
    progress_update = pyqtSignal(int)
    log_msg = pyqtSignal(str, str)
    finished = pyqtSignal(bool)

    BLOCO = 1024                                            # Bytes por escrita (para a barra de progresso)

    def __init__(self):
        super().__init__()
        self.alvo = None
        self.payload = b""
        self.endereco = END_BOOT

    def set_payload(self, data, alvo, endereco=END_BOOT):
        self.payload, self.alvo, self.endereco = bytes(data), alvo, endereco

    def run(self):
        try:
            a, dados = self.alvo, self.payload
            dados += b"\x00" * (-len(dados) % 4)
            a.modo_depurador()
            a.para()
            self.log_msg.emit(f"Gravando {len(dados)} bytes na RAM pelo depurador...", "info")
            for i in range(0, len(dados), self.BLOCO):
                a.escreve_memoria(self.endereco + i, dados[i:i + self.BLOCO])
                self.progress_update.emit(int(min(i + self.BLOCO, len(dados)) * 100 / len(dados)))
            if a.le_memoria(self.endereco, len(dados)) != dados:
                raise ErroAlvo("a memória lida não bate com o programa enviado")
            a.reset_halt(self.endereco)
            a._escreve([CMD_CLR_REGS])
            self.log_msg.emit("Programa conferido na RAM; núcleo parado no começo dele.", "success")
            self.finished.emit(True)
        except (ErroAlvo, OSError) as e:
            self.log_msg.emit(f"Erro no envio pelo depurador: {e}", "error")
            self.finished.emit(False)


class ServidorGDB(QThread):
    """O servidor do GDB do SoC dentro da GUI: espera o GDB em localhost:<porta_tcp>."""
    log_msg = pyqtSignal(str, str)

    def __init__(self, ser, porta_tcp=3333):
        super().__init__()
        self.ser, self.porta_tcp = ser, porta_tcp
        self._parar = threading.Event()
        self._sock = None
        self._con = None

    def run(self):
        servidor = Servidor(Alvo(ser=self.ser))
        try:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._sock.bind(("127.0.0.1", self.porta_tcp))
            self._sock.listen(1)
            self._sock.settimeout(0.3)
        except OSError as e:
            self.log_msg.emit(f"Não abri a porta TCP {self.porta_tcp}: {e}", "error")
            return
        self.log_msg.emit(f"Servidor do GDB esperando em localhost:{self.porta_tcp}", "success")
        while not self._parar.is_set():
            try:
                con, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            con.settimeout(None)
            con.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._con = con
            self.log_msg.emit("GDB conectado.", "info")
            try:
                servidor.atende(con)
            except OSError:
                pass
            finally:
                self._con = None
                con.close()
            self.log_msg.emit("GDB desconectado; o programa segue rodando.", "info")
        self._sock.close()

    def parar(self):
        """Fecha o servidor; se o GDB estiver conectado, derruba a conexão (o programa segue rodando)."""
        self._parar.set()
        con = self._con
        if con is not None:
            try:
                con.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.wait(3000)
