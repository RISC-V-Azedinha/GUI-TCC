# controllers/main_controller.py
import os
import subprocess
import re
import struct
import serial
import time
from PyQt5.QtCore import QTimer
import qtawesome as qta
from core.serial_worker import FPGALoader
from core.depurador import (Alvo, ErroAlvo, detecta, nome_motivo, nome_excecao, acesso_memoria,
                            CarregadorDepurador, ServidorGDB, N_HWBP, RSN_BKP, RSN_EBREAK, RSN_WATCH,
                            CSR_MCAUSE, CSR_MTVAL, CSR_MINSTRET)
from core.gdbserver import texto_identificacao
from core.toolchain import bundled_bin_dir
from core.connection_manager import ConnectionManager
from core.paths import artifact_path
from core.toolchain import find_toolchain, gcc_command, NO_WINDOW

class MiniAssembler:
    """Traduz código Assembly RISC-V RV32I para Código de Máquina (Inteiros 32 bits)"""
    REGS = {
        'x0':0, 'zero':0, 'x1':1, 'ra':1, 'x2':2, 'sp':2, 'x3':3, 'gp':3,
        'x4':4, 'tp':4, 'x5':5, 't0':5, 'x6':6, 't1':6, 'x7':7, 't2':7,
        'x8':8, 's0':8, 'fp':8, 'x9':9, 's1':9, 'x10':10, 'a0':10,
        'x11':11, 'a1':11, 'x12':12, 'a2':12, 'x13':13, 'a3':13,
        'x14':14, 'a4':14, 'x15':15, 'a5':15, 'x16':16, 'a6':16,
        'x17':17, 'a7':17, 'x18':18, 's2':18, 'x19':19, 's3':19,
        'x20':20, 's4':20, 'x21':21, 's5':21, 'x22':22, 's6':22,
        'x23':23, 's7':23, 'x24':24, 's8':24, 'x25':25, 's9':25,
        'x26':26, 's10':26, 'x27':27, 's11':27, 'x28':28, 't3':28,
        'x29':29, 't4':29, 'x30':30, 't5':30, 'x31':31, 't6':31
    }

    @classmethod
    def assemble(cls, code_str):
        lines = code_str.split('\n')
        labels = {}
        clean_lines = []
        pc = 0

        for line in lines:
            line = line.split('#')[0].strip() 
            if not line or line.startswith('.'): continue
            if ':' in line:
                label, rest = line.split(':', 1)
                labels[label.strip()] = pc
                if rest.strip():
                    clean_lines.append(rest.strip())
                    pc += 4
            else:
                clean_lines.append(line)
                pc += 4

        machine_code = []
        pc = 0
        for line in clean_lines:
            parts = re.sub(r'[,()]', ' ', line).split()
            op = parts[0].lower()
            args = parts[1:]

            if op == 'li':   
                op = 'addi'
                args = [args[0], 'x0', args[1]]
            elif op == 'mv': 
                op = 'addi'
                args = [args[0], args[1], '0']
            elif op == 'j':  
                op = 'jal'
                args = ['x0', args[0]]

            instr_bin = 0
            try:
                if op == 'addi':
                    rd, rs1, imm = cls.REGS[args[0]], cls.REGS[args[1]], int(args[2], 0) & 0xFFF
                    instr_bin = (imm << 20) | (rs1 << 15) | (0 << 12) | (rd << 7) | 0x13
                elif op == 'add':
                    rd, rs1, rs2 = cls.REGS[args[0]], cls.REGS[args[1]], cls.REGS[args[2]]
                    instr_bin = (0 << 25) | (rs2 << 20) | (rs1 << 15) | (0 << 12) | (rd << 7) | 0x33
                elif op == 'sw': 
                    rs2, imm, rs1 = cls.REGS[args[0]], int(args[1], 0) & 0xFFF, cls.REGS[args[2]]
                    imm11_5 = (imm >> 5) & 0x7F
                    imm4_0 = imm & 0x1F
                    instr_bin = (imm11_5 << 25) | (rs2 << 20) | (rs1 << 15) | (2 << 12) | (imm4_0 << 7) | 0x23
                elif op in ['beq', 'bne']:
                    rs1, rs2 = cls.REGS[args[0]], cls.REGS[args[1]]
                    offset = (labels[args[2]] - pc) & 0x1FFF
                    imm12 = (offset >> 12) & 1
                    imm11 = (offset >> 11) & 1
                    imm10_5 = (offset >> 5) & 0x3F
                    imm4_1 = (offset >> 1) & 0xF
                    funct3 = 0x0 if op == 'beq' else 0x1
                    instr_bin = (imm12 << 31) | (imm10_5 << 25) | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) | (imm4_1 << 8) | (imm11 << 7) | 0x63
                elif op == 'lui':
                    rd, imm = cls.REGS[args[0]], int(args[1], 0) & 0xFFFFF
                    instr_bin = (imm << 12) | (rd << 7) | 0x37
                elif op == 'jal':
                    rd = cls.REGS[args[0]]
                    offset = (labels[args[1]] - pc) & 0x1FFFFF   # 21 bits: o bit 20 é o sinal
                    imm20 = (offset >> 20) & 1
                    imm10_1 = (offset >> 1) & 0x3FF
                    imm11 = (offset >> 11) & 1
                    imm19_12 = (offset >> 12) & 0xFF
                    instr_bin = (imm20 << 31) | (imm10_1 << 21) | (imm11 << 20) | (imm19_12 << 12) | (rd << 7) | 0x6F
                elif op == 'wfi':
                    instr_bin = 0x10500073
                else:
                    print(f"Instrução {op} não suportada pelo MiniAssembler.")
                    return []

                machine_code.append(instr_bin)
                pc += 4
            except Exception as e:
                print(f"Erro ao montar '{line}': {e}")
                return []
        return machine_code


class MainController:
    def __init__(self, model, view):
        self.model = model
        self.view = view
        
        # MÁQUINA DE ESTADOS DO CONTROLADOR (A chave para não misturar!)
        self.exec_mode = 'SIM' # Modos: 'SIM' ou 'HW'
        self.view.set_execution_mode('SIM')
        self.hw_running = False
        
        self.run_timer = QTimer()
        self.run_timer.timeout.connect(self.handle_step)
        
        self.conn_mgr = ConnectionManager()
        self.fpga_worker = FPGALoader()
        self.debug_ser = None 
        # Depurador para o GDB (bitstream v2.1+): mesma camada do servidor do GDB do SoC
        self.alvo = None
        self.tem_gdb = False
        self.loader_gdb = CarregadorDepurador()
        self.loader_gdb.log_msg.connect(self.display_log)
        self.bkps = {}                  # linha do editor -> endereço (breakpoints de hardware)
        self.enderecos_mem = set()      # Palavras mostradas no painel de memória no modo placa
        self.ultimo_mcause = 0
        self.servidor_gdb = None
        self.ser_gdb = None
        
        # CONEXÕES DE SINAIS
        self.view.request_upload.connect(self.on_click_upload)
        self.view.request_step.connect(self.handle_step)
        self.view.request_run_toggle.connect(self.handle_run_toggle)
        self.view.request_reset_fpga.connect(self.handle_hw_reset) 
        self.view.request_set_bkp.connect(self.handle_set_bkp)
        self.view.request_clr_bkp.connect(self.handle_clr_bkp)
        self.view.request_del_bkp.connect(self.handle_del_bkp)
        self.view.editor.textChanged.connect(self.on_editor_changed)
        self.view.request_arch.connect(self.on_arch_changed)

        if hasattr(self, 'io_view') or True:
            # Isso pode ser feito aqui ou logo após registrar a io_view no main.py
            pass

        self.view.btn_sync.setText(" Disconnect HW")
        self.view.btn_sync.setIcon(qta.icon('fa5s.unlink', color='white'))
        self.view.btn_sync.setStyleSheet("background-color: #ef4444; color: white; border: none;")
        self.view.request_sync_fpga.connect(self.close_serial)

        self.fpga_worker.log_msg.connect(self.display_log)
        self.fpga_worker.progress_update.connect(self.view.progressBar.setValue)
        self.fpga_worker.finished.connect(self.on_upload_finished)

        self.loaded_code = "" # NOVA VARIÁVEL
        self.handle_reset(self.view.editor.toPlainText())

    # ==========================================
    # GERENCIADOR DE CONEXÃO PERSISTENTE 
    # ==========================================
    def _get_serial(self):
        if self.debug_ser is None or not self.debug_ser.is_open:
            port = self.conn_mgr.get_port()
            baud = self.conn_mgr.get_baud()
            # Pede a porta ao dono atual (OS Console / Neural Network), que a fecha antes
            self.conn_mgr.claim_port("rv32i", self.close_serial)
            try:
                self.debug_ser = serial.Serial(port, baud, rtscts=False, dsrdtr=False, timeout=0.1)
                self.debug_ser.rts = False
                time.sleep(0.05)
                self.debug_ser.write(b'\xCA\xFE\xBA\xBE')
                time.sleep(0.02)
                self.alvo = Alvo(ser=self.debug_ser)
                self.tem_gdb = detecta(self.debug_ser)
                if self.tem_gdb:
                    self.display_log("Depurador conectado (bitstream v2.1+: envio pela RAM, 4 breakpoints, "
                                     "memória da placa).", "info")
                else:
                    self.display_log("Depurador conectado (bitstream anterior à v2.1: 1 breakpoint, envio pelo "
                                     "bootloader).", "info")
            except Exception as e:
                self.conn_mgr.release_port("rv32i")
                self.display_log(f"Erro ao abrir porta de debug: {e}", "error")
                return None
        return self.debug_ser

    def close_serial(self):
        """Volta forçadamente para o Modo de Simulação Local."""
        self.conn_mgr.release_port("rv32i")
        if self.debug_ser and self.debug_ser.is_open:
            self.debug_ser.rts = True 
            self.debug_ser.close()
            self.debug_ser = None
        self.alvo = None
        self.tem_gdb = False
        self.bkps = {}
            
        self.exec_mode = 'SIM'
        self.hw_running = False
        self.run_timer.stop()
        self.view.set_run_state(False)
        self.view.set_execution_mode('SIM')

        # Garante que a interface reflita o estado de "sem upload"
        self.view.progressBar.setValue(0)
        
        self.display_log("Conexão Serial Liberada. Retornando ao Modo de Simulação.", "info")

    def _auto_sync(self):
        ser = self._get_serial()
        if ser and self.tem_gdb:
            self._sync_gdb()
        elif ser:
            ser.reset_input_buffer()
            ser.write(b'\x10') # CMD_READ_REG
            dados = ser.read(132)
            if len(dados) == 132:
                regs = [int.from_bytes(dados[i*4 : i*4+4], 'little') for i in range(32)]
                hw_pc = int.from_bytes(dados[128:132], 'little')
                
                if hw_pc >= 0x80000800:
                    logical_pc = (hw_pc - 0x80000800) // 4
                else:
                    logical_pc = 0
                
                self.model.pc = logical_pc
                self.model.stage = 0 
                self.model.halted = False 
                
                if logical_pc >= len(self.model.instructions):
                    self.model.halted = True
                
                self.view.update_hardware_ui(regs, self.model.memory, self._estagio_placa())
                self.view.highlight_line(self.model.get_current_line())

    def _sync_gdb(self):
        """Registradores, memória e exceções lidos da placa pelo depurador (bitstream v2.1+)."""
        a = self.alvo
        try:
            regs = a.le_registradores()
            hw_pc = regs[32]
            # Painel de memória: as palavras que o programa já acessou e a que a próxima instrução vai acessar
            try:
                instr = int.from_bytes(a.le_memoria(hw_pc, 4), 'little')
                end = acesso_memoria(instr, regs)
                if end is not None:
                    self.enderecos_mem.add(end)
            except ErroAlvo:
                pass
            memoria = {}
            for end in sorted(self.enderecos_mem):
                try:
                    memoria[end] = int.from_bytes(a.le_memoria(end, 4), 'little')
                except ErroAlvo:
                    self.enderecos_mem.discard(end)          # Fora do mapa: a instrução vai gerar uma exceção
            mcause = a.le_csr(CSR_MCAUSE)
            if mcause != self.ultimo_mcause and mcause != 0:
                mtval = a.le_csr(CSR_MTVAL)
                self.display_log(f"Exceção: {nome_excecao(mcause)} (mcause = {mcause}, mtval = 0x{mtval:08X}). "
                                 "O PC foi para o mtvec.", "error")
            self.ultimo_mcause = mcause
        except ErroAlvo as e:
            self.display_log(f"O depurador não respondeu: {e}", "error")
            return

        logical_pc = (hw_pc - 0x80000800) // 4 if hw_pc >= 0x80000800 else 0
        self.model.pc = logical_pc
        self.model.stage = 0
        self.model.halted = logical_pc >= len(self.model.instructions)
        self.view.update_hardware_ui(regs[:32], memoria, self._estagio_placa())
        self.view.highlight_line(self.model.get_current_line())

    def _estagio_placa(self):
        """Estágio aceso no modo placa: parado entre instruções, o multiciclo está no IF; no pipeline, os estágios
        não são visíveis pelo depurador (um passo conclui uma instrução), e nenhum acende."""
        return 0 if self.model.arch == "multi" else -1

    def _identifica_placa(self):
        """Lê o sysid (núcleo parado) e ajusta o emulador ao núcleo do bitstream."""
        try:
            ident = self.alvo.identifica()
        except ErroAlvo:
            return
        if ident is None:
            return
        self.display_log(f"Placa: {texto_identificacao(ident)}.", "info")
        arch = {"multiciclo": "multi", "pipeline": "pipeline"}.get(ident["nucleo"])
        if arch:
            self.model.set_arch(arch)
            self.view.set_arch(arch, travado=True)

    def on_arch_changed(self, arch):
        """O usuário trocou o núcleo emulado (só no modo simulação: na placa, vale o do bitstream)."""
        self.model.set_arch(arch)
        if self.exec_mode == 'SIM':
            self.handle_reset(self.view.editor.toPlainText())
            nome = "pipeline de 5 estágios" if arch == "pipeline" else "multiciclo"
            self.view.log(f">> Núcleo emulado: {nome}.", "#10b981")

    def _instrucoes_executadas(self):
        try:
            return self.alvo.le_csr(CSR_MINSTRET)
        except ErroAlvo:
            return None

    def _inicia_envio(self, payload, progresso_cb, fim_cb):
        """Envia o programa pelo depurador (v2.1+) ou pelo bootloader, ligando os sinais à aba que pediu."""
        ser = self._get_serial()
        if not ser:
            fim_cb(False)
            return
        loader = self.loader_gdb if self.tem_gdb else self.fpga_worker
        for sinal in (loader.progress_update, loader.finished):
            try:
                sinal.disconnect()
            except TypeError:
                pass
        loader.progress_update.connect(progresso_cb)
        loader.finished.connect(fim_cb)
        if self.tem_gdb:
            loader.set_payload(payload, self.alvo)
        else:
            loader.set_payload(payload, ser)
        loader.start()

    # ==========================================
    # SERVIDOR DO GDB (LAB 2 - I/O)
    # ==========================================
    def handle_gdb_server(self, ligar):
        if ligar:
            self._liga_servidor_gdb()
        else:
            self._para_servidor_gdb()

    def _io_log(self, msg, tipo="info"):
        cores = {"error": "#ef4444", "success": "#10b981", "info": "#38bdf8"}
        if hasattr(self, 'io_view'):
            self.io_view.log(msg, cores.get(tipo, "#cbd5e1"))

    def _liga_servidor_gdb(self):
        # A placa passa a ser do servidor: a GUI fecha a sessão dela e abre a porta para ele
        self.run_timer.stop()
        self.hw_running = False
        self.close_serial()
        port, baud = self.conn_mgr.get_port(), self.conn_mgr.get_baud()
        self.conn_mgr.claim_port("gdb", self._para_servidor_gdb)
        try:
            ser = serial.Serial(port, baud, rtscts=False, dsrdtr=False, timeout=1)
            ser.rts = False
            time.sleep(0.02)
            ser.write(b'\xCA\xFE\xBA\xBE')
            time.sleep(0.02)
            if not detecta(ser):
                ser.rts = True
                ser.close()
                raise IOError("o bitstream da placa não tem o depurador para o GDB (grave a v2.1 ou mais nova)")
            ser.rts = True                  # O programa segue rodando até o GDB conectar
        except (serial.SerialException, IOError) as e:
            self.conn_mgr.release_port("gdb")
            self._io_log(f"[GDB] Não deu para iniciar o servidor: {e}", "error")
            self.io_view.set_gdb_state(False)
            return
        self.ser_gdb = ser
        self.servidor_gdb = ServidorGDB(ser)
        self.servidor_gdb.log_msg.connect(lambda m, t: self._io_log(f"[GDB] {m}", t))
        self.servidor_gdb.start()
        self.io_view.set_gdb_state(True)

        elf = os.path.abspath(os.path.join("build", "fpga", "bin", "gui_io_temp.elf"))
        gdb = os.path.join(bundled_bin_dir(), "riscv-none-elf-gdb")
        if not os.path.exists(gdb) and not os.path.exists(gdb + ".exe"):
            gdb = "riscv-none-elf-gdb"
        self._io_log("[GDB] Em outro terminal, com o programa já enviado pelo botão Compile & Flash:", "info")
        self._io_log(f'&nbsp;&nbsp;"{gdb}" "{elf}" -ex "target extended-remote :3333"', "success")
        self._io_log("[GDB] Comandos úteis: break main, continue, next, step, print, info registers, "
                     "watch, monitor reset halt. Ao sair do GDB, o programa segue rodando.", "info")

    def _para_servidor_gdb(self):
        if self.servidor_gdb is not None:
            self.servidor_gdb.parar()
            self.servidor_gdb = None
            self._io_log("[GDB] Servidor parado.", "info")
        if self.ser_gdb is not None:
            try:
                self.ser_gdb.rts = True
                self.ser_gdb.close()
            except serial.SerialException:
                pass
            self.ser_gdb = None
        self.conn_mgr.release_port("gdb")
        if hasattr(self, 'io_view'):
            self.io_view.set_gdb_state(False)

    def handle_io_uart_transmit(self, char_str):
        """Transmite dados brutos em tempo real para a CPU RISC-V via USB-UART."""
        if self.exec_mode == 'HW':
            ser = self._get_serial()
            if ser and ser.is_open:
                try:
                    # Codifica o caractere (ex: 'A' -> b'A') e joga no canal físico
                    ser.write(char_str.encode('utf-8', errors='ignore'))
                except Exception as e:
                    print(f"Erro na transmissão interactiva UART: {e}")

    def on_editor_changed(self):
        """Callback disparado instantaneamente a cada tecla digitada no editor de código."""
        # Só executamos a rotina de interrupção se a placa estava conectada 
        # ou se a barra de progresso estava indicando algum upload prévio.
        if self.exec_mode == 'HW' or self.view.progressBar.value() > 0:
            
            # Corta a telemetria com o Hardware
            self.exec_mode = 'SIM'
            self.view.set_execution_mode('SIM')
            self.hw_running = False
            self.run_timer.stop()
            self.view.set_run_state(False)
            
            # Zera a barra de progresso visualmente no ato da digitação
            self.view.progressBar.setValue(0)
            
            # Imprime o aviso uma única vez (sem limpar a tela)
            self.display_log("Edição detectada: Sincronia com FPGA perdida. Retornando à Simulação.", "info")

    def on_tab_changed(self, index):
        """Disparado quando a aba do QStackedWidget muda."""
        # Se o usuário saiu da aba do Core RV32I (Índice 0)
        if index != 0:
            # 1. Interrompe cronômetros e timers de execução em background
            self.run_timer.stop()
            self.hw_running = False
            self.view.set_run_state(False)
            
            # 2. Zera a barra de progresso de upload e limpa o histórico de logs da UI
            self.view.progressBar.setValue(0)
            self.view.clear_log()
            
            # 3. Remove marcações visuais de linhas executadas (highlighter roxo)
            if hasattr(self.view, 'clear_highlight'):
                self.view.clear_highlight()
            else:
                self.view.highlight_line(-1) # Força um índice inválido para remover o destaque
                
            # 4. Remove o break-point visual e, se houver sessão de debug aberta, o da FPGA
            #    (não abre a porta serial só para isso quando estamos em simulação)
            self.view.clear_breakpoints_ui()
            if self.debug_ser and self.debug_ser.is_open:
                self.handle_clr_bkp()
            
            # 5. Restabelece o hardware para o estado inicial se estivesse conectado em modo placa
            if self.exec_mode == 'HW':
                ser = self._get_serial()
                if ser:
                    try:
                        ser.rts = False
                        ser.write(b'\x09\x00\x00\x00\x00') # Configura PC de Boot = ROM (0x00000000)
                        time.sleep(0.01)
                        ser.write(b'\x08')                 # Emite comando de Reset / Halt
                        time.sleep(0.01)
                        ser.write(b'\x0A')                 # Força limpeza física dos registradores
                        ser.reset_input_buffer()
                    except Exception as e:
                        print(f"Erro ao resetar hardware na troca de aba: {e}")
            
            # 6. Zera completamente o estado interno do emulador de simulação local (inclusive o pipeline)
            self.model.parse_code(self.view.editor.toPlainText())
            
            # Atualiza o painel de registradores e limpa o mapeamento de memória na interface
            self.view.update_hardware_ui(self.model.regs, {}, 0 if self.model.arch == "multi" else -1,
                                         None if self.model.arch == "multi" else [("", -1)] * 5)
            
            # Retorna o estado operacional padrão para o modo de simulação local seguro
            self.exec_mode = 'SIM'
            self.view.set_execution_mode('SIM')

    def on_upload_finished(self, success):
        """Ao terminar de subir código, entramos oficialmente no Modo Hardware!"""
        if success:
            self.exec_mode = 'HW'
            self.view.set_execution_mode('HW', self.tem_gdb)
            self.hw_running = False
            self.view.mem_table.setRowCount(0)
            self.enderecos_mem = set()
            self.ultimo_mcause = 0
            if self.tem_gdb:
                self._identifica_placa()
            self._rearma_breakpoints()
            self._auto_sync() 

    # ==========================================
    # LÓGICA DE CONTROLE DE FLUXO DO CORE
    # ==========================================
    def on_click_upload(self):
        asm_code = self.view.editor.toPlainText()
        self.handle_reset(asm_code) 
        
        instructions = MiniAssembler.assemble(asm_code) 
        if not instructions:
            self.display_log("Erro no Assembler.", "error")
            return

        binary_data = self.model.get_binary_image(instructions)
        self.view.progressBar.setValue(0)
        self._inicia_envio(binary_data, self.view.progressBar.setValue, self.on_upload_finished)

    def handle_hw_reset(self):
        """Reseta o estado atual respeitando estritamente o modo de execução ativo (SIM ou HW)."""
        asm_code = self.view.editor.toPlainText()
        
        # ----------------------------------------------------
        # RESET NO MODO SIMULAÇÃO
        # ----------------------------------------------------
        if self.exec_mode == 'SIM':
            # Reseta o emulador interno e limpa o console
            self.handle_reset(asm_code)
            
            # Garante que a tabela de RAM da simulação seja zerada visualmente
            self.view.mem_table.setRowCount(0)
            
            # Força a interface a se manter no estado visual de simulação
            self.view.set_execution_mode('SIM')
            self.view.log(">> Simulação Local Reiniciada.", "#3b82f6")

        # ----------------------------------------------------
        # RESET NO MODO HARDWARE (FPGA)
        # ----------------------------------------------------
        elif self.exec_mode == 'HW':
            self.handle_reset(asm_code) # Limpa o modelo local de espelho
            ser = self._get_serial()
            
            if ser:
                self.hw_running = False
                self.view.set_run_state(False)
                
                try:
                    ser.rts = False
                    time.sleep(0.02)
                    ser.write(b'\x09\x00\x08\x00\x80') # Boot = RAM
                    time.sleep(0.01)
                    ser.write(b'\x08') # Reset Halt
                    time.sleep(0.01)
                    ser.write(b'\x0A') # Limpa Regs
                    ser.reset_input_buffer()
                    
                    self.view.set_execution_mode('HW', self.tem_gdb)
                    self.display_log("Hardware Resetado (PC = 0x80000800). Modo Placa ativo.", "success")
                    self._auto_sync()
                except Exception as e:
                    self.display_log(f"Erro ao enviar comandos de reset à FPGA: {e}", "error")
                    # Fallback de segurança caso a comunicação caia no meio do reset
                    self.exec_mode = 'SIM'
                    self.view.set_execution_mode('SIM')
            else:
                # Se o usuário tentar dar reset em modo HW mas a serial caiu/desconectou
                self.exec_mode = 'SIM'
                self.view.set_execution_mode('SIM')

    def handle_step(self):
        # ----------------------------------------------------
        # STEP NA SIMULAÇÃO LOCAL
        # ----------------------------------------------------
        if self.exec_mode == 'SIM':
            self._check_code_changes() 
            if not self.model.halted:
                success, msg, stage = self.model.clock_tick()
                if self.model.arch == "pipeline":
                    # Todos os estágios trabalham ao mesmo tempo: acende os ocupados e marca no editor a
                    # instrução de cada um, com a cor do estágio
                    self.view.update_hardware_ui(self.model.regs, self.model.memory, -1,
                                                 self.model.pipeline_view())
                    self.view.highlight_line(-1)
                    if not success and self.run_timer.isActive():
                        self.run_timer.stop()
                        self.view.set_run_state(False)
                    if msg:
                        self.view.log(msg, "#cbd5e1")
                    return
                # Exibe o estágio que ACABOU de executar (o mesmo do log) e a linha
                # da instrução dona desse estágio, e não o próximo estado da FSM.
                # Ex.: 'j' acende IF -> ID -> EX na própria linha antes de saltar.
                self.view.update_hardware_ui(self.model.regs, self.model.memory, stage)
                self.view.highlight_line(self.model.get_exec_line())
                if msg:
                    self.view.log(msg, ["#38bdf8", "#818cf8", "#c084fc", "#f472b6", "#fb923c"][stage] if 0<=stage<=4 else "#cbd5e1")

        # ----------------------------------------------------
        # STEP / POLLING NO HARDWARE (FPGA)
        # ----------------------------------------------------
        elif self.exec_mode == 'HW':
            ser = self._get_serial()
            
            if self.hw_running:
                if ser and ser.in_waiting:
                    try:
                        # --- MODIFICAÇÃO DO ROTEAR DE TRAFEGO ---
                        # Se a aba ativa for a do Laboratório 2 (I/O)
                        if hasattr(self, 'io_view') and self.io_view.isVisible():
                            chunk = ser.read(ser.in_waiting)
                            text = chunk.decode('utf-8', errors='ignore')
                            if text:
                                # Joga os dados capturados direto na janela do terminal!
                                self.io_view.append_uart_output(text)
                        else:
                            # Caso contrário, mantém o comportamento original de Debug / Breakpoint (Lab 1)
                            chunk = ser.read(ser.in_waiting)
                            if b'\xBB' in chunk and self.tem_gdb:
                                self._parada_gdb()
                            elif b'\xBB' in chunk: 
                                self.display_log("BREAKPOINT DE HARDWARE ATINGIDO!", "error")
                                self.run_timer.stop()
                                self.hw_running = False
                                self.view.set_run_state(False)
                                ser.rts = False
                                time.sleep(0.01)
                                ser.write(b'\xCA\xFE\xBA\xBE')
                                time.sleep(0.02)
                                self._auto_sync()
                    except Exception as e:
                        print(f"Erro no Polling Serial: {e}")
            else:
                # MODO PAUSADO
                if ser and self.tem_gdb:
                    try:
                        self.alvo.modo_depurador()
                        self.alvo.passo()
                    except ErroAlvo as e:
                        self.display_log(f"Passo falhou: {e}", "error")
                    self._auto_sync()
                elif ser:
                    ser.rts = False
                    ser.write(b'\x03') 
                    time.sleep(0.01)   
                    self._auto_sync()

    def _parada_gdb(self):
        """O depurador avisou que o núcleo parou sozinho: confere o motivo (um 0xBB também pode ser saída)."""
        a = self.alvo
        a.modo_depurador()
        a.para()
        motivo = a.status()
        if motivo & 0x0F not in (RSN_BKP, RSN_EBREAK, RSN_WATCH):
            a.continua()
            return
        self.run_timer.stop()
        self.hw_running = False
        self.view.set_run_state(False)
        pc = a.le_registradores()[32]
        n = self._instrucoes_executadas()
        extra = f"; {n} instruções executadas desde o reset (minstret)" if n is not None else ""
        self.display_log(f"Parada: {nome_motivo(motivo)} em 0x{pc:08X}{extra}.", "error")
        self._auto_sync()

    def handle_run_toggle(self):
        # ----------------------------------------------------
        # RUN/PAUSE NA SIMULAÇÃO LOCAL
        # ----------------------------------------------------
        if self.exec_mode == 'SIM':
            self._check_code_changes() 
            if self.run_timer.isActive():
                self.run_timer.stop()
                self.view.set_run_state(False)
                self.view.log(">> Simulação Pausada.", "#f59e0b")
            else:
                if self.model.halted:
                    self.handle_reset(self.view.editor.toPlainText())
                self.run_timer.start(100) 
                self.view.set_run_state(True)
                self.view.log(">> Simulação contínua...", "#3b82f6")

        # ----------------------------------------------------
        # RUN/PAUSE NO HARDWARE (FPGA)
        # ----------------------------------------------------
        elif self.exec_mode == 'HW':
            if self.hw_running:
                # O BOTÃO PAUSE FOI CLICADO
                self.run_timer.stop() # <-- CORREÇÃO CRÍTICA: Desliga a metralhadora de steps
                self.hw_running = False
                self.view.set_run_state(False)
                ser = self._get_serial()
                if ser and self.tem_gdb:
                    self.alvo.modo_depurador()
                    self.alvo.para()
                    self._auto_sync()
                    n = self._instrucoes_executadas()
                    if n is not None:
                        self.view.log(f">> {n} instruções executadas desde o reset (minstret).", "#8B9BB4")
                elif ser:
                    ser.rts = False
                    time.sleep(0.01)
                    ser.write(b'\xCA\xFE\xBA\xBE') # Assume o controlo da FSM
                    time.sleep(0.02)
                    self._auto_sync() # Atualiza a GUI com o PC atual
                self.view.log(">> Hardware Pausado.", "#f59e0b")
            else:
                # O BOTÃO RUN FOI CLICADO
                if self.model.halted:
                    self.handle_hw_reset()
                ser = self._get_serial()
                if ser:
                    self.hw_running = True
                    self.view.set_run_state(True)
                    if self.tem_gdb:
                        self.alvo.continua()
                    else:
                        ser.write(b'\x02') # CMD_RESUME
                        time.sleep(0.01)
                        ser.rts = True
                    self.run_timer.start(100) # Liga o timer para fazer o polling (ver abaixo)
                    self.view.log(">> Hardware em execução livre...", "#3b82f6")

    # ==========================================
    # ARMA/DESARMA BREAKPOINTS DE HARDWARE
    # ==========================================
    def _com_nucleo_parado(self, acao):
        """Executa acao() com o núcleo parado (o depurador só aceita comandos assim) e retoma se rodava."""
        rodando = self.hw_running
        self.alvo.modo_depurador()
        if rodando:
            self.alvo.para()
        try:
            return acao()
        finally:
            if rodando:
                self.alvo.continua()

    def _rearma_breakpoints(self):
        """Depois de um envio, recalcula os endereços das linhas marcadas (o código pode ter mudado)."""
        if not self.tem_gdb:
            return
        self.alvo.limpa_breakpoints()
        self.bkps = {}
        texto = self.view.editor.toPlainText()
        for linha in sorted(self.view.bkp_lines):
            addr = self._calculate_pc_from_line(texto, linha)
            if addr is not None and self.alvo.poe_hwbp(addr):
                self.bkps[linha] = addr
            else:
                self.view.remove_breakpoint_ui(linha)

    def handle_set_bkp(self, line_idx):
        addr = self._calculate_pc_from_line(self.view.editor.toPlainText(), line_idx)
        if addr is not None and self._get_serial() and self.tem_gdb:
            self.exec_mode = 'HW'
            self.view.set_execution_mode('HW', True)
            if self._com_nucleo_parado(lambda: self.alvo.poe_hwbp(addr)):
                self.bkps[line_idx] = addr
                self.display_log(f"Breakpoint em 0x{addr:08X} ({len(self.bkps)} de {N_HWBP}).", "error")
            else:
                self.view.remove_breakpoint_ui(line_idx)
                self.display_log(f"O SoC tem {N_HWBP} breakpoints de hardware, e todos estão em uso.", "error")
        elif addr is not None:
            # Bitstream anterior à v2.1: um breakpoint só (o novo substitui o anterior)
            self.view.set_breakpoints_ui({line_idx})
            ser = self._get_serial()
            if ser:
                self.exec_mode = 'HW'
                self.view.set_execution_mode('HW', self.tem_gdb)
                was_running = self.hw_running 
                
                ser.rts = False
                time.sleep(0.01)
                
                # 1. Se a FPGA estiver rodando, FORÇA o Halt para a FSM aceitar comandos
                if was_running:
                    ser.write(b'\xCA\xFE\xBA\xBE') # Assume o controle (Entra em Debug Mode)
                    time.sleep(0.02) # Tempo vital para o VHDL processar a mudança de estado
                
                # 2. Agora a placa está ouvindo: Envia o comando de Set BKP
                ser.write(b'\x05')
                ser.write(struct.pack('<I', addr))
                time.sleep(0.01)
                self.display_log(f"BKP Armado na RAM em 0x{addr:08X}", "error")
                
                # 3. Se estava rodando antes, devolve para o Run State
                if was_running:
                    ser.write(b'\x02') # CMD_RESUME
                    time.sleep(0.01)
                    ser.rts = True     # Libera a placa
        else:
            self.view.remove_breakpoint_ui(line_idx)
            self.display_log("Linha inválida para BKP.", "error")

    def handle_del_bkp(self, line_idx):
        addr = self.bkps.pop(line_idx, None)
        if self.tem_gdb and addr is not None and self.debug_ser and self.debug_ser.is_open:
            self._com_nucleo_parado(lambda: self.alvo.tira_hwbp(addr))
            self.display_log(f"Breakpoint em 0x{addr:08X} removido.", "success")
        elif not self.tem_gdb and self.debug_ser and self.debug_ser.is_open:
            self.handle_clr_bkp()

    def handle_clr_bkp(self):
        if self.tem_gdb and self.debug_ser and self.debug_ser.is_open:
            self._com_nucleo_parado(self.alvo.limpa_breakpoints)
            self.bkps = {}
            self.display_log("Breakpoints removidos.", "success")
            return
        ser = self._get_serial()
        if ser:
            was_running = self.hw_running
            
            ser.rts = False
            time.sleep(0.01)
            
            # Mesma lógica para limpar: precisa estar em Halt
            if was_running:
                ser.write(b'\xCA\xFE\xBA\xBE')
                time.sleep(0.02)

            ser.write(b'\x06')
            time.sleep(0.01)
            self.display_log("BKP Removido.", "success")
            
            if was_running:
                ser.write(b'\x02') # CMD_RESUME
                time.sleep(0.01)
                ser.rts = True

    def display_log(self, message, msg_type):
        colors = {"error": "#ef4444", "success": "#10b981", "info": "#38bdf8"}
        self.view.log(f"[FPGA] {message}", colors.get(msg_type, "#cbd5e1"))

    def handle_reset(self, code_text: str):
        self.loaded_code = code_text # <--- ATUALIZADO AQUI
        self.run_timer.stop()
        self.view.set_run_state(False)
        self.model.parse_code(code_text)
        vazio = [("", -1)] * 5 if self.model.arch == "pipeline" else None
        self.view.update_hardware_ui(self.model.regs, {}, -1, vazio)
        self.view.clear_log()
        self.view.log(">> Emulador Resetado.", "#10b981")

    def _calculate_pc_from_line(self, text, target_line):
        lines = text.split('\n')
        pc = 0x80000800
        for i, raw_line in enumerate(lines):
            line = raw_line.split('#')[0].strip()
            if i == target_line:
                if not line or line.endswith(':') or line.startswith('.'): return None
                return pc
            if line and not line.endswith(':') and not line.startswith('.'):
                pc += 4
        return None
    
    def _check_code_changes(self):
        """Verifica se o usuário alterou o código e garante o sincronismo."""
        current_code = self.view.editor.toPlainText()
        
        if current_code != self.loaded_code:
            was_hw = (self.exec_mode == 'HW')
            
            # 1. Força a queda imediata para o modo de Simulação e para o hardware
            self.exec_mode = 'SIM'
            self.hw_running = False
            self.view.set_execution_mode('SIM')

            # 2. Zera a barra de progresso visualmente
            self.view.progressBar.setValue(0)
            
            # 3. Reseta o emulador local com o novo código (Isso limpa os logs antigos)
            self.handle_reset(current_code)
            
            # 4. Imprime as mensagens de aviso sobre o que acabou de acontecer
            if was_hw:
                self.display_log("ALERTA: Código alterado! Conexão com a FPGA suspensa. Retornando à Simulação.", "error")
            else:
                self.display_log("Código editado. Simulação reiniciada automaticamente.", "info")
                
    def cleanup_hardware(self):
        """Chamado automaticamente ao fechar a aplicação para não deixar a FPGA em estado zumbi."""
        self._para_servidor_gdb()
        if self.debug_ser and self.debug_ser.is_open:
            try:
                # 1. Assume o controle para garantir que a placa nos ouça
                self.debug_ser.rts = False
                time.sleep(0.01)
                self.debug_ser.write(b'\xCA\xFE\xBA\xBE')
                time.sleep(0.02)
                
                # 2. Remove possíveis break-points pendentes
                self.debug_ser.write(b'\x06') # CMD_CLR_BKP
                time.sleep(0.01)
                
                # 3. Força a placa a voltar pro Boot ROM (0x000) e dá um Reset
                self.debug_ser.write(b'\x09\x00\x00\x00\x00')
                time.sleep(0.01)
                self.debug_ser.write(b'\x08') # Reset Halt
                time.sleep(0.01)
                self.debug_ser.write(b'\x0A') # Limpa Registradores
                time.sleep(0.01)
                
                # 4. DESTRAVA A PLACA: Manda um Resume para ela voltar a operar livremente
                self.debug_ser.write(b'\x02') # CMD_RESUME
                
                # ==============================================================
                # A MÁGICA ESTÁ AQUI:
                # Força o SO a esvaziar o buffer e garantir que tudo viajou pelo cabo USB.
                self.debug_ser.flush() 
                time.sleep(0.05) # Dá um tempinho extra pro chip USB da placa processar
                # ==============================================================
                
                # Libera o barramento e fecha a porta de vez com segurança
                self.debug_ser.rts = True
                self.debug_ser.close()
                print("Hardware destravado e conexão limpa com sucesso.")
            except Exception as e:
                print(f"Erro na limpeza de saída do hardware: {e}")
                
    # ==========================================
    # C COMPILATION & UPLOAD (LAB 2 - I/O)
    # ==========================================
    def handle_io_compile_upload(self, c_code):
        import os
        import subprocess
        import glob
        
        ser = self._get_serial()
        if not ser:
            if hasattr(self, 'io_view'):
                self.io_view.log("[ERRO] FPGA Desconectada. Verifique a aba Config.", "#ef4444")
                self._reset_io_ui_state()
            return

        # 1. PREPARA OS DIRETÓRIOS E ARQUIVOS
        app_name = "gui_io_temp"
        build_dir = os.path.join("build", "fpga", "bin")
        os.makedirs(build_dir, exist_ok=True)

        c_file_path = os.path.join(build_dir, f"{app_name}.c")
        elf_path = os.path.join(build_dir, f"{app_name}.elf")
        bin_path = os.path.join(build_dir, f"{app_name}.bin")

        try:
            with open(c_file_path, "w", encoding="utf-8") as f:
                f.write(c_code)
        except Exception as e:
            if hasattr(self, 'io_view'):
                self.io_view.log(f"[ERRO] Falha ao salvar arquivo temporário: {e}", "#ef4444")
                self._reset_io_ui_state()
            return

        # 2. RESOLVE O TOOLCHAIN (distribuído com a aplicação ou instalado no sistema)
        toolchain = find_toolchain()
        if toolchain is None:
            if hasattr(self, 'io_view'):
                self.io_view.log("[ERRO FATAL] RISC-V Toolchain não encontrado! Instale o riscv64-unknown-elf-gcc "
                                 "ou rode 'python tools/fetch_toolchain.py'.", "#ef4444")
                self._reset_io_ui_state()
            return
        gcc_bin, objcopy_bin, libc_flags = toolchain

        # Arquivos de suporte baseados na sua estrutura do Makefile
        bsp_dir = artifact_path("bsp")
        linker_script = artifact_path("link.ld")
        startup_s = artifact_path("start.s")

        if not os.path.exists(startup_s) or not os.path.exists(linker_script):
            if hasattr(self, 'io_view'):
                self.io_view.log("[ERRO FATAL] Arquivos base 'start.s' ou 'link.ld' não encontrados na pasta 'artifacts/'.", "#ef4444")
                self._reset_io_ui_state()
            return

        # 3. ETAPA DE COMPILAÇÃO (GCC)
        if hasattr(self, 'io_view'):
            self.io_view.log(">> Compilando código fonte via RISC-V GCC...", "#38bdf8")
            
        gcc_cmd = gcc_command(gcc_bin, libc_flags, elf_path, c_file_path)

        try:
            result_gcc = subprocess.run(gcc_cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
            if result_gcc.returncode != 0:
                if hasattr(self, 'io_view'):
                    self.io_view.log(f"[ERRO DE COMPILAÇÃO C]\n{result_gcc.stderr}", "#ef4444")
                    self._reset_io_ui_state()
                return
        except FileNotFoundError:
            if hasattr(self, 'io_view'):
                self.io_view.log("[ERRO FATAL] RISC-V Toolchain não encontrado! Verifique a pasta 'toolchain/bin'.", "#ef4444")
                self._reset_io_ui_state()
            return
        except Exception as e:
            if hasattr(self, 'io_view'):
                self.io_view.log(f"[ERRO FATAL] {e}", "#ef4444")
                self._reset_io_ui_state()
            return

        # 4. ETAPA DE EXTRAÇÃO DO BINÁRIO (OBJCOPY)
        if hasattr(self, 'io_view'):
            self.io_view.log(">> Linkagem concluída. Extraindo arquivo .bin...", "#e2e8f0")
            
        objcopy_cmd = [
            objcopy_bin,
            "-O", "binary",
            elf_path,
            bin_path
        ]

        try:
            result_obj = subprocess.run(objcopy_cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
            if result_obj.returncode != 0:
                if hasattr(self, 'io_view'):
                    self.io_view.log(f"[ERRO NO OBJCOPY]\n{result_obj.stderr}", "#ef4444")
                    self._reset_io_ui_state()
                return
        except Exception as e:
            if hasattr(self, 'io_view'):
                self.io_view.log(f"[ERRO FATAL] {e}", "#ef4444")
                self._reset_io_ui_state()
            return

        # 5. CARREGA O BINÁRIO FINAL PARA O UPLOAD
        if not os.path.exists(bin_path):
            if hasattr(self, 'io_view'):
                self.io_view.log("[ERRO] O arquivo .bin não foi gerado pelo Objcopy.", "#ef4444")
                self._reset_io_ui_state()
            return

        with open(bin_path, "rb") as f:
            binary_payload = f.read()

        if hasattr(self, 'io_view'):
            size_kb = len(binary_payload) / 1024
            self.io_view.log(f">> Sucesso! Binário gerado: {size_kb:.2f} KB. Iniciando Upload Serial...", "#10b981")
            self.io_view.btn_upload.setText(" Flashing...")

        self._inicia_envio(binary_payload, self.io_view.progressBar.setValue, self.on_io_upload_finished)
        
    def _reset_io_ui_state(self):
        """Função auxiliar para destravar a interface se algo der errado no upload/compilação do Lab 2."""
        if hasattr(self, 'io_view'):
            self.io_view.btn_upload.setEnabled(True)
            self.io_view.btn_upload.setText(" Compile & Flash FPGA")
            self.io_view.progressBar.hide()
            
    def on_io_upload_finished(self, success):
        """Callback após a FPGA receber o kernel compilado."""
        if hasattr(self, 'io_view'):
            self._reset_io_ui_state()
            if success:
                self.io_view.log(">> Flash concluído! FPGA rodando o driver em C.", "#10b981")
                self.exec_mode = 'HW'
                self.hw_running = True
                
                ser = self._get_serial()
                if ser:
                    ser.write(b'\x02') # CMD_RESUME (Dá o "Play" no processador)
                    time.sleep(0.01)
                    ser.rts = True     # Libera o controle do barramento de Debug
                    
                    # =========================================================
                    # A LINHA QUE FALTAVA: Ligar a "escuta" da Serial na GUI!
                    self.run_timer.start(50) # Atualiza o terminal a cada 50ms
                    # =========================================================
                    
            else:
                self.io_view.log("[ERRO] Falha na comunicação com a FPGA durante o envio.", "#ef4444")