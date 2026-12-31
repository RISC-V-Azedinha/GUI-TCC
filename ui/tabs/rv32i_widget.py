# ui/main_window.py
import os
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, 
                             QPushButton, QLabel, QPlainTextEdit, QTextEdit, 
                             QFrame, QSplitter, QTableWidget, QTableWidgetItem, 
                             QHeaderView, QAbstractItemView, 
                             QProgressBar, QSizePolicy, QMenu, QAction, QComboBox) 
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor, QTextFormat, QTextCursor
import qtawesome as qta

from ..components.elided_label import ElidedLabel
from ..components.highlighter import RISCVHighlighter
from artifacts import sample_code

# ==========================================
# WIDGET DO EMULADOR RV32I
# ==========================================
class RV32IWidget(QWidget):
    """Isolamos o layout do Emulador RV32I em um Widget próprio."""
    request_reset = pyqtSignal(str)
    request_reset_fpga = pyqtSignal()
    request_step = pyqtSignal()
    request_run_toggle = pyqtSignal()
    request_upload = pyqtSignal()     
    request_sync_fpga = pyqtSignal()
    request_set_bkp = pyqtSignal(int)
    request_clr_bkp = pyqtSignal()
    request_del_bkp = pyqtSignal(int)
    request_arch = pyqtSignal(str)      # "multi" ou "pipeline"

    def __init__(self):
        super().__init__()
        w_layout = QVBoxLayout(self)
        w_layout.setContentsMargins(20, 16, 20, 20)
        w_layout.setSpacing(16)
        
        # 1. Pipeline
        pipeline_frame = QFrame()
        self.pipeline_frame = pipeline_frame
        pipeline_frame.setStyleSheet("background-color: #0B0D12; border: 1px solid #2A2F3A; border-radius: 4px; padding: 2px;")
        pipeline_frame.setFixedHeight(34)
        pipeline_frame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        
        pipe_layout = QHBoxLayout(pipeline_frame)
        pipe_layout.setContentsMargins(2, 2, 2, 2)
        pipe_layout.setSpacing(4)
        
        self.stage_labels = []
        for s in ["IF", "ID", "EX", "MEM", "WB"]:
            lbl = QLabel(s)
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setProperty("class", "PipelineStage")
            # Ignored: o texto da instrução (no pipeline) não alarga o painel
            lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
            self.stage_labels.append(lbl)
            pipe_layout.addWidget(lbl)
            
        # Núcleo emulado: o multiciclo (um estágio por clock) ou o pipeline (os 5 estágios ao mesmo tempo). No
        # modo placa, a escolha segue o núcleo do bitstream (lido do sysid)
        self.arch_combo = QComboBox()
        self.arch_combo.addItem("Multiciclo", "multi")
        self.arch_combo.addItem("Pipeline", "pipeline")
        self.arch_combo.setToolTip("Microarquitetura emulada. No modo placa, segue o núcleo do bitstream.")
        self.arch_combo.setFixedHeight(30)
        self.arch_combo.currentIndexChanged.connect(
            lambda _: self.request_arch.emit(self.arch_combo.currentData()))

        # 2. Botões de Emulação
        self.btn_reset = QPushButton(" Reset")
        self.btn_reset.setIcon(qta.icon('fa5s.sync-alt', color='#f8fafc'))
        self.btn_reset.setProperty("class", "ActionBtn")
        self.btn_reset.clicked.connect(self.request_reset_fpga.emit) 
        
        self.btn_step = QPushButton(" Step (Clock)")
        self.btn_step.setIcon(qta.icon('fa5s.step-forward', color='#f8fafc'))
        self.btn_step.setProperty("class", "ActionBtn")
        self.btn_step.clicked.connect(self.request_step.emit)
        
        self.btn_run = QPushButton(" Run")
        self.btn_run.setIcon(qta.icon('fa5s.play', color='white'))
        self.btn_run.setProperty("class", "ActionBtn PrimaryBtn")
        self.btn_run.clicked.connect(self.request_run_toggle.emit)
        
        self.btn_sync = QPushButton(" Sync Hardware")
        self.btn_sync.setIcon(qta.icon('fa5s.satellite-dish', color='white'))
        self.btn_sync.setProperty("class", "ActionBtn")
        self.btn_sync.setStyleSheet("background-color: #6366f1; color: white; border: none;")
        self.btn_sync.clicked.connect(self.request_sync_fpga.emit)

        # 3. Botão de Upload e Barra de Progresso
        self.btn_upload = QPushButton(" Upload FPGA")
        self.btn_upload.setIcon(qta.icon('fa5s.cloud-upload-alt', color='white'))
        self.btn_upload.setProperty("class", "ActionBtn SuccessBtn")
        self.btn_upload.setFixedHeight(34)
        self.btn_upload.clicked.connect(self.request_upload.emit)

        self.progressBar = QProgressBar()
        self.progressBar.setRange(0, 100)
        self.progressBar.setValue(0)
        self.progressBar.setFixedHeight(34)
        self.progressBar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.progressBar.setStyleSheet("""
            QProgressBar { border: 1px solid #2A2F3A; border-radius: 4px; text-align: center; color: white; background-color: #0B0D12;}
            QProgressBar::chunk { background-color: #5DB373; border-radius: 3px; }
        """)

        # ==========================================
        # MONTAGEM DA ÁREA CENTRAL (Splitter)
        # ==========================================
        main_splitter = QSplitter(Qt.Horizontal)
        main_splitter.setHandleWidth(25)
        
        # --- PAINEL ESQUERDO ---
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        
        top_editor_layout = QHBoxLayout()
        top_editor_layout.setSpacing(4)
        editor_icon = QLabel()
        editor_icon.setPixmap(qta.icon('fa5s.file-code', color='#8B9BB4').pixmap(16, 16))
        top_editor_layout.addWidget(editor_icon)
        
        editor_label = QLabel("Código Assembly")
        editor_label.setStyleSheet("font-weight:700; color:#8B9BB4; background-color: transparent;")
        top_editor_layout.addWidget(editor_label)
        self.mode_indicator = QLabel("MODO: SIMULAÇÃO LOCAL")
        self.mode_indicator.setStyleSheet("color: #3b82f6; font-weight: bold; padding-left: 8px; background: transparent;")
        top_editor_layout.addWidget(self.mode_indicator)
        top_editor_layout.addStretch()
        arch_label = QLabel("Núcleo:")
        arch_label.setStyleSheet("color:#8B9BB4; background-color: transparent;")
        top_editor_layout.addWidget(arch_label)
        top_editor_layout.addWidget(self.arch_combo)
        top_editor_layout.addWidget(self.btn_reset)
        top_editor_layout.addWidget(self.btn_step)
        top_editor_layout.addWidget(self.btn_run)
        top_editor_layout.addWidget(self.btn_sync)
        
        left_layout.addLayout(top_editor_layout)
        
        self.editor = QPlainTextEdit()
        self.editor.setViewportMargins(15, 0, 0, 0)
        self.highlighter = RISCVHighlighter(self.editor.document())
        code = sample_code.code
        self.editor.setPlainText(code)
        left_layout.addWidget(self.editor)
        
        bottom_editor_layout = QHBoxLayout()
        bottom_editor_layout.setContentsMargins(0, 10, 0, 0)
        bottom_editor_layout.addWidget(self.progressBar)
        bottom_editor_layout.addWidget(self.btn_upload)
        
        left_layout.addLayout(bottom_editor_layout)
        
        # --- PAINEL DIREITO ---
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        
        right_layout.addWidget(pipeline_frame)
        right_layout.addSpacing(10)
        
        hw_splitter = QSplitter(Qt.Vertical)
        
        tabela_moderna_css = """
            QTableWidget { border: none; background-color: transparent; }
            QHeaderView::section { background-color: transparent; color: #6CA1A2; border: none; border-bottom: 2px solid #6CA1A2; font-size: 12px; font-weight: bold; padding: 4px; }
            QTableWidget::item { border-bottom: 1px solid #1A1D24; }
        """
        
        reg_widget = QWidget()
        reg_layout = QVBoxLayout(reg_widget)
        reg_layout.setContentsMargins(0,0,0,0)
        reg_layout.addLayout(self._section_title('fa5s.table', "Banco de Registradores (RegFile)"))
        
        self.reg_table = QTableWidget(32, 3)
        self.reg_table.setStyleSheet(tabela_moderna_css)
        self.reg_table.setHorizontalHeaderLabels(["Reg", "ABI", "Valor"])
        self.reg_table.verticalHeader().setVisible(False)
        self.reg_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.reg_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.reg_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.reg_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.abi_names = ["zero","ra","sp","gp","tp","t0","t1","t2","s0","s1","a0","a1","a2","a3","a4","a5","a6","a7","s2","s3","s4","s5","s6","s7","s8","s9","s10","s11","t3","t4","t5","t6"]
        
        for i in range(32):
            self.reg_table.setItem(i, 0, self._create_item(f"x{i}"))
            self.reg_table.setItem(i, 1, self._create_item(self.abi_names[i], "#8B9BB4"))
            self.reg_table.setItem(i, 2, self._create_item("0", "#6CA1A2"))
            
        reg_layout.addWidget(self.reg_table)
        
        self.mem_widget = QWidget() 
        mem_layout = QVBoxLayout(self.mem_widget)
        mem_layout.setContentsMargins(0,0,0,0)
        mem_layout.addSpacing(10)
        mem_layout.addLayout(self._section_title('fa5s.database', "Memória RAM (Data)"))
        
        self.mem_table = QTableWidget(0, 2)
        self.mem_table.setStyleSheet(tabela_moderna_css)
        self.mem_table.setHorizontalHeaderLabels(["Endereço", "Valor"])
        self.mem_table.verticalHeader().setVisible(False)
        self.mem_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.mem_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.mem_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        
        mem_layout.addWidget(self.mem_table)
        
        hw_splitter.addWidget(reg_widget)
        hw_splitter.addWidget(self.mem_widget)
        hw_splitter.setStretchFactor(0, 1) 
        hw_splitter.setStretchFactor(1, 1) 
        
        right_layout.addWidget(hw_splitter)
        
        main_splitter.addWidget(left_widget)
        main_splitter.addWidget(right_widget)
        
        main_splitter.setSizes([800, 350]) 
        main_splitter.setStretchFactor(0, 7) 
        main_splitter.setStretchFactor(1, 3)
        
        w_layout.addWidget(main_splitter, 1) 
        
        # ==========================================
        # CONSOLE INFERIOR
        # ==========================================
        console_label = QLabel(" OS Console / Execution Log")
        console_label.setStyleSheet("font-weight:700; color:#8B9BB4; background-color: transparent;")
        w_layout.addWidget(console_label)
        
        self.console = QTextEdit()
        self.console.setObjectName("TerminalOutput")
        self.console.setViewportMargins(15, 0, 0, 0)
        self.console.setReadOnly(True)
        self.console.setFixedHeight(140)
        self.console.append(">> Ambiente Emulador Inicializado com Sucesso (núcleo multiciclo).")
        w_layout.addWidget(self.console)
        
        # Setup do Context Menu para Breakpoints
        self.editor.setContextMenuPolicy(Qt.CustomContextMenu)
        self.editor.customContextMenuRequested.connect(self.show_editor_menu)
        self.bkp_lines = set()          # Linhas com breakpoint (até 4 no bitstream v2.1+, 1 nos anteriores)
        self.current_exec_line = -1
        self.pipe_lines = []            # Pipeline: (linha, estágio) das instruções em andamento

    def _section_title(self, icon_name: str, text: str) -> QHBoxLayout:
        """Título de painel no mesmo padrão do cabeçalho do editor (ícone flat + texto)."""
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 5)
        icon = QLabel()
        icon.setPixmap(qta.icon(icon_name, color='#8B9BB4').pixmap(14, 14))
        icon.setStyleSheet("background-color: transparent;")
        label = ElidedLabel(text)
        label.setStyleSheet("font-weight:700; color:#8B9BB4; background-color: transparent;")
        layout.addWidget(icon)
        layout.addWidget(label)
        layout.addStretch()
        return layout

    def _create_item(self, text: str, color: str = "#e2e8f0") -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setTextAlignment(Qt.AlignCenter)
        item.setForeground(QColor(color))
        return item

    def log(self, msg: str, color: str = "#cbd5e1"):
        self.console.append(f"<span style='color:{color};'>{msg}</span>")
        sb = self.console.verticalScrollBar()
        sb.setValue(sb.maximum())
        
    def clear_log(self):
        self.console.clear()
        
    def set_execution_mode(self, mode: str, mostra_memoria: bool = False):
        """Altera os painéis e o indicador visual baseado no modo de execução.

        No modo placa, a memória só aparece com o depurador da v2.1+, que a lê da placa."""
        if mode == 'HW':
            self.mode_indicator.setText("MODO: FPGA (HARDWARE)")
            self.mode_indicator.setStyleSheet("color: #ef4444; font-weight: bold; padding-left: 8px; background: transparent;")
            self.mem_widget.setVisible(mostra_memoria)
        else:
            self.mode_indicator.setText("MODO: SIMULAÇÃO LOCAL")
            self.mode_indicator.setStyleSheet("color: #3b82f6; font-weight: bold; padding-left: 8px; background: transparent;")
            self.mem_widget.setVisible(True) # Mostra a memória na simulação
            self.arch_combo.setEnabled(True)  # Na simulação, o usuário escolhe o núcleo

    def set_run_state(self, is_running: bool):
        """Altera o texto, ícone e cor do botão para refletir o estado."""
        if is_running:
            self.btn_run.setText(" Pause")
            self.btn_run.setIcon(qta.icon('fa5s.pause', color='white'))
            # Fundo Laranja (Alerta) quando está a rodar e o botão serve para pausar
            self.btn_run.setStyleSheet("background-color: #f59e0b; color: white; border: none; font-weight: bold; border-radius: 4px;")
        else:
            self.btn_run.setText(" Run")
            self.btn_run.setIcon(qta.icon('fa5s.play', color='white'))
            # Fundo Azul (Ação) quando está parado e o botão serve para rodar
            self.btn_run.setStyleSheet("background-color: #3b82f6; color: white; border: none; font-weight: bold; border-radius: 4px;")

    def update_memory_view(self, address: int, value: int):
        addr_hex = f"0x{address:08X}" 
        for row in range(self.mem_table.rowCount()):
            item = self.mem_table.item(row, 0)
            if item and item.text() == addr_hex:
                self.mem_table.item(row, 1).setText(str(value))
                return

        row_idx = self.mem_table.rowCount()
        self.mem_table.insertRow(row_idx)
        self.mem_table.setItem(row_idx, 0, self._create_item(addr_hex, "#F3F3F3"))
        self.mem_table.setItem(row_idx, 1, self._create_item(str(value), "#6CA1A2"))
        self.mem_table.sortItems(0, Qt.AscendingOrder)

# Dentro da classe RV32IWidget em ui/main_window.py

    STAGE_NAMES = ("IF", "ID", "EX", "MEM", "WB")
    STAGE_COLORS = ("#38bdf8", "#818cf8", "#c084fc", "#f472b6", "#fb923c")   # As cores do log

    def set_arch(self, arch: str, travado: bool = False):
        """Mostra o núcleo escolhido sem emitir request_arch; travado = escolhido pela placa."""
        self.arch_combo.blockSignals(True)
        self.arch_combo.setCurrentIndex(max(0, self.arch_combo.findData(arch)))
        self.arch_combo.blockSignals(False)
        self.arch_combo.setEnabled(not travado)

    def update_hardware_ui(self, regs: list, memory: dict, stage: int, pipe=None):
        """stage: o estágio aceso no multiciclo (-1: nenhum). pipe: no pipeline, (instrução, linha) de cada
        estágio; acende todos os ocupados, com o mnemônico da instrução, e marca as linhas no editor."""
        for i, lbl in enumerate(self.stage_labels):
            if pipe is not None:
                texto = pipe[i][0]
                lbl.setText(f"{self.STAGE_NAMES[i]}<br><span style='font-size:7pt; font-weight:normal;'>"
                            f"{texto.split()[0]}</span>" if texto else self.STAGE_NAMES[i])
                lbl.setToolTip(texto)
                lbl.setStyleSheet("padding: 2px 0px;")       # Sem o recuo lateral: cabe o mnemônico
                ativo = bool(texto)
            else:
                lbl.setText(self.STAGE_NAMES[i])
                lbl.setToolTip("")
                lbl.setStyleSheet("")
                ativo = i == stage
            lbl.setProperty("class", "PipelineStageActive" if ativo else "PipelineStage")
            lbl.style().unpolish(lbl)
            lbl.style().polish(lbl)
        # No pipeline, duas linhas por estágio: o nome e a instrução
        self.pipeline_frame.setFixedHeight(50 if pipe is not None else 34)
        self.pipe_lines = [(linha, i) for i, (_, linha) in enumerate(pipe) if linha >= 0] if pipe else []
        self.update_editor_highlights()

        # Atualiza Registradores
        for i in range(32):
            current_val = regs[i]
            item = self.reg_table.item(i, 2)
            if int(item.text()) != current_val:
                item.setText(str(current_val))
                item.setBackground(QColor("#2A2F3A")) 
                item.setForeground(QColor("#DC673E")) 
            else:
                item.setBackground(QColor("transparent"))
                item.setForeground(QColor("#6CA1A2")) 

        # --- CORREÇÃO: CRIA E ATUALIZA A MEMÓRIA RAM DINAMICAMENTE ---
        for addr, val in memory.items():
            self.update_memory_view(addr, val)
        
    def show_editor_menu(self, position):
        menu = QMenu()
        menu.setStyleSheet("QMenu { background-color: #1A1D24; color: #E2E8F0; border: 1px solid #2A2F3A; } QMenu::item:selected { background-color: #3B82F6; }")
        
        toggle_bkp_action = QAction(qta.icon('fa5s.circle', color='#ef4444'), "Liga/desliga breakpoint nesta linha", self)
        toggle_bkp_action.triggered.connect(self.toggle_breakpoint)
        menu.addAction(toggle_bkp_action)
        
        # Adiciona a ação padrão de limpar BKP
        clear_bkp_action = QAction(qta.icon('fa5.circle', color='#8B9BB4'), "Remover todos os breakpoints", self)
        clear_bkp_action.triggered.connect(self.clear_breakpoint)
        menu.addAction(clear_bkp_action)
        
        menu.exec_(self.editor.viewport().mapToGlobal(position))

    def update_editor_highlights(self):
        """Renderizador unificado com posicionamento absoluto de bloco."""
        selections = []

        # 1. Pinta os Breakpoints (Vermelho Escuro)
        for linha in sorted(self.bkp_lines):
            sel_bkp = QTextEdit.ExtraSelection()
            sel_bkp.format.setBackground(QColor("#451a1e"))
            sel_bkp.format.setProperty(QTextFormat.FullWidthSelection, True)
            cursor = self.editor.textCursor()
            cursor.setPosition(self.editor.document().findBlockByNumber(linha).position())
            sel_bkp.cursor = cursor
            selections.append(sel_bkp)

        # 2. Pipeline: cada instrução em andamento com a cor do seu estágio (a mais nova por cima)
        for linha, estagio in sorted(self.pipe_lines, key=lambda p: -p[1]):
            sel = QTextEdit.ExtraSelection()
            cor = QColor(self.STAGE_COLORS[estagio])
            cor.setAlpha(60)
            sel.format.setBackground(cor)
            sel.format.setProperty(QTextFormat.FullWidthSelection, True)
            cursor = self.editor.textCursor()
            cursor.setPosition(self.editor.document().findBlockByNumber(linha).position())
            sel.cursor = cursor
            selections.append(sel)

        # 3. Pinta a Linha de Execução Atual do PC (Azul Escuro)
        if self.current_exec_line >= 0 and not self.pipe_lines:
            sel_exec = QTextEdit.ExtraSelection()
            if self.current_exec_line in self.bkp_lines:
                sel_exec.format.setBackground(QColor("#4c1d95")) 
            else:
                sel_exec.format.setBackground(QColor("#1e293b")) 
                
            sel_exec.format.setProperty(QTextFormat.FullWidthSelection, True)
            cursor = self.editor.textCursor()
            # NOVA LÓGICA: Posicionamento absoluto e infalível
            cursor.setPosition(self.editor.document().findBlockByNumber(self.current_exec_line).position())
            sel_exec.cursor = cursor
            selections.append(sel_exec)

        self.editor.setExtraSelections(selections)

    def highlight_line(self, line_idx: int):
        self.current_exec_line = line_idx
        self.update_editor_highlights()

    def toggle_breakpoint(self):
        linha = self.editor.textCursor().blockNumber()
        if linha in self.bkp_lines:
            self.bkp_lines.discard(linha)
            self.update_editor_highlights()
            self.request_del_bkp.emit(linha)
        else:
            self.bkp_lines.add(linha)
            self.update_editor_highlights()
            self.request_set_bkp.emit(linha)

    def clear_breakpoint(self):
        self.clear_breakpoints_ui()
        self.request_clr_bkp.emit()

    def clear_breakpoints_ui(self):
        """Remove apenas a marcação visual dos breakpoints (sem falar com o hardware)."""
        self.bkp_lines = set()
        self.update_editor_highlights()

    def remove_breakpoint_ui(self, linha: int):
        self.bkp_lines.discard(linha)
        self.update_editor_highlights()

    def set_breakpoints_ui(self, linhas):
        self.bkp_lines = set(linhas)
        self.update_editor_highlights()

    