"""Conversation evidence and editable-profile Auriga preview, separate from raw logs."""
from reconstruction.client_names import empty_client_names,quest_reference,item_name
import json
from copy import deepcopy
from dataclasses import asdict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QPushButton,
                               QPlainTextEdit, QSplitter, QLabel, QFileDialog, QMessageBox,
                               QTabWidget, QTableWidget, QTableWidgetItem, QAbstractItemView, QCheckBox, QMenu,
                               QApplication, QDialog, QDialogButtonBox, QLineEdit, QSpinBox)
from reconstruction.auriga import AurigaRenderer
from reconstruction.dialogue_review import build_review_queue
from reconstruction.timing import build_timeline
from reconstruction.touch import is_touch, compare_conversation_trials, format_trial_comparison
from reconstruction.speech_origin import index_player_notifications
from reconstruction.branches import build_merged, observation_key, npc_identity
from gui.timing_comparison import TimingComparisonPanel
from gui.event_trials import EventTrialPanel
from gui.external_presentations import ExternalPresentationPanel
from gui.deferred_json import DeferredJsonView
from gui.merge_worker import MergeWorker
from storage.observation_export import save_observations, save_observation_text

# Above this many conversations, build_merged runs in MergeWorker (stale keys discarded).
MERGE_ASYNC_THRESHOLD = 64

INTERVAL_LABELS = {'anchor': '基準', 'input_wait': '入力応答まで', 'during_input_wait': '入力待ち中',
                   'observation_only': '同一接続の変化・起因未確定',
                   'unanswered_termination': '未応答のまま終了',
                   'boundary': 'マップ移動', 'response_latency': '操作後の応答',
                   'autonomous_gap': '入力を挟まない間隔', 'ambiguous': '対応不明', 'invalid_time': '時刻不正'}
KIND_LABELS = {'dialogue_size':'会話サイズ', 'dialogue_position':'会話位置', 'dialogue_alignment':'会話整列', 'npc_display_action': 'NPC外見変更', 'script_command': '受信命令候補', 'visibility_action': 'NPC表示状態変更', 'status_action': '状態異常通知', 'progress_action': '会話中プログレスバー', 'open': '会話開始', 'mes': '台詞', 'emotion': 'エモーション', 'effect': 'エフェクト', 'sound': '効果音',
               'announcement': 'アナウンス（会話中の関連観測）',
               'unittalk': 'ユニット発言',
               'effect_remove': 'エフェクト解除',
               'effect_value': '値付きエフェクト',
               'late_continue': '終了後のnext応答候補', 'late_choice': '終了後の選択応答候補',
               'late_number_reply': '終了後の数値応答候補', 'late_text_reply': '終了後の文字応答候補',
               'resource_zeny': 'Zeny観測', 'resource_base_exp': 'BaseExp観測', 'resource_job_exp': 'JobExp観測',
               'resource_item_gain': '所持品増加', 'resource_item_loss': '所持品減少',
               'resource_quest_add': 'クエスト追加観測', 'resource_quest_delete': 'クエスト削除観測',
               'resource_quest_state': 'クエスト状態観測',
               'resource_quest_count': 'クエスト目標数観測',
               'next': '次へ待機', 'continue': '次へ操作',
               'menu': '選択肢', 'choice': '選択操作', 'number': '数値入力待機', 'text': '文字入力待機',
               'number_reply': '数値入力', 'text_reply': '文字入力', 'close': '終了待機',
               'dismiss': '終了操作', 'cutin': 'カットイン', 'clear': '会話消去', 'map_changed': 'マップ移動',
               'shop_opened': 'ショップ遷移', 'barter_opened': '拡張barter遷移',
               'post_close_warp': 'close応答後のマップ移動',
               'classchange': '外見変更', 'progressbar': 'プログレスバー', 'viewpoint': 'マップマーカー',
               'overhead': '頭上メッセージ'}
QUALITY_LABELS = {'start_unobserved': '会話開始が未観測', 'incomplete_context': '会話が中断・不完全',
                  'dialogue_issue': '会話の対応に問題あり', 'invalid_time': '時刻が不正・逆行',
                  'assumed_boundary': '途中取得に基づく会話', 'unmatched_reply': '対応しない応答',
                  'ambiguous_interval': '区間の対応が不明', 'overlapping_prompt': '入力要求の重複', 'unanswered_termination': '未応答のままサーバー終了（タイムアウト疑い）'}


def presentation_document_key(store):
    """Invalidate the presentations JSON only when its source collections change.

    DialogueStore.revision also advances for mes/menu/path updates that do not
    alter the presentations tab payload. Length plus latest packet_index covers
    append-only growth; in-place suppress of script_command fields is rare and
    still refreshed on the next presentation/quest/command/progress append.
    """
    presentations = store.presentation_observations
    quests = store.quest_observations
    commands = store.commands.observations
    progress = store.progress.records
    return (
        store,
        len(presentations), store.presentation_dropped,
        presentations[-1]['packet_index'] if presentations else -1,
        len(quests), store.quest_dropped,
        quests[-1]['packet_index'] if quests else -1,
        len(commands), store.commands.dropped,
        commands[-1]['packet_index'] if commands else -1,
        len(progress), store.progress.dropped, store.progress.pending_evicted,
        store.progress.capture_resets, len(store.progress.pending),
        progress[-1]['packet_index'] if progress else -1,
    )


class DialoguePanel(QWidget):
    def __init__(self, store, show_source, *, names=None):
        super().__init__()
        self.store, self.show_source = store, show_source
        self.names=names if names is not None else empty_client_names()
        self.quest_references = {}
        self.quest_reference_path = None
        self.questinfo_draft_store = store
        self.questinfo_drafts = {}
        self.revision = -1
        self._refreshed_store = None
        self._json_state = None
        layout = QVBoxLayout(self)
        self.caption = QLabel('Auriga会話候補。起因・変数判定は生成対象外です。')
        layout.addWidget(self.caption)
        actions = QHBoxLayout()
        self.selection = QComboBox()
        self.selection.currentIndexChanged.connect(self.refresh_selected)
        actions.addWidget(self.selection, 1)
        for title, callback in [('生成形式を再読込', self.refresh_selected), ('根拠パケット', self.jump),
                                ('コード保存…', lambda: self.save(False)), ('会話JSON保存…', lambda: self.save(True))]:
            button = QPushButton(title)
            if title == 'コード保存…':
                menu = QMenu(button)
                menu.addAction('会話本文を保存…', callback)
                menu.addAction('配置付きNPCファイルを保存…', self.save_npc_file)
                button.setMenu(menu)
            else:
                button.clicked.connect(callback)
            actions.addWidget(button)
        layout.addLayout(actions)
        merge_actions = QHBoxLayout()
        self.merge_checkbox = QCheckBox('同一NPCの観測経路を統合')
        self.merge_checkbox.toggled.connect(self.refresh_selected)
        merge_actions.addWidget(self.merge_checkbox)
        self.merge_status = QLabel()
        self.merge_status.setWordWrap(True)
        merge_actions.addWidget(self.merge_status, 1)
        merge_save = QPushButton('統合JSON保存…')
        merge_save.clicked.connect(self.save_merged)
        merge_save.setToolTip('統合した会話の根拠を保存します。配置付きコードの全件出力は上部の出力メニューから行います。')
        merge_actions.addWidget(merge_save)
        layout.addLayout(merge_actions)
        self._merge_key = None
        self._merge_report = None
        self._merge_worker = None
        self._merge_pending_key = None
        self.merge_async_threshold = MERGE_ASYNC_THRESHOLD
        split = QSplitter(Qt.Vertical)
        self.splitter = split
        split.setChildrenCollapsible(False)
        self.code, self.evidence = QPlainTextEdit(), DeferredJsonView(ensure_current=self.ensure_json_current)
        self.code.setReadOnly(True)
        self.evidence.setReadOnly(True)
        self.code.setPlaceholderText('NPCへ話しかけると、観測した経路のコード候補を表示します。')
        split.addWidget(self.code)
        details = QTabWidget()
        self.details_tabs = details
        details.setUsesScrollButtons(True)
        timeline_page = QWidget()
        timeline_layout = QVBoxLayout(timeline_page)
        self.timing_caption = QLabel('時間差は取得時刻の実測値です。サーバーのタイマー設定値ではありません。')
        self.timing_caption.setWordWrap(True)
        timeline_layout.addWidget(self.timing_caption)
        self.timeline = QTableWidget(0, 8)
        self.timeline.setHorizontalHeaderLabels(['開始から ms', '直前から ms', '入力要求から ms',
                                                '区間', '操作／表示', 'PacketID', '品質', '対象・本文・クエスト参考値'])
        self.timeline.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.timeline.setSelectionMode(QAbstractItemView.SingleSelection)
        self.timeline.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.timeline.setColumnWidth(2, 130)
        self.timeline.setColumnWidth(3, 170)
        self.timeline.setColumnWidth(4, 130)
        self.timeline.itemDoubleClicked.connect(lambda _: self.jump())
        timeline_layout.addWidget(self.timeline)
        timeline_layout.addWidget(QLabel(
            '資源変化の命令採用（Zeny／アイテム／マップ）。起因は未確定のまま。未確認行はコメントのみ。'))
        self.resource_adoption = QTableWidget(0, 4)
        self.resource_adoption.setHorizontalHeaderLabels(['採用', '種別', '要約', 'Packet'])
        self.resource_adoption.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.resource_adoption.setSelectionMode(QAbstractItemView.SingleSelection)
        self.resource_adoption.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.resource_adoption.setMaximumHeight(140)
        self.resource_adoption.setColumnWidth(0, 50)
        self.resource_adoption.setColumnWidth(1, 110)
        self.resource_adoption.setColumnWidth(2, 280)
        self.resource_adoption.itemChanged.connect(self.toggle_resource_adoption)
        timeline_layout.addWidget(self.resource_adoption)
        details.addTab(timeline_page, '時間経過')
        self.timing_comparison = TimingComparisonPanel(store, show_source)
        details.addTab(self.timing_comparison, '反復比較')
        self.presentations = DeferredJsonView(ensure_current=self.ensure_json_current)
        self.presentations.setReadOnly(True)
        details.addTab(self.presentations, '並行・会話外演出')
        self.external_presentations = ExternalPresentationPanel(
            show_source, store=store, on_changed=self._external_adoption_changed)
        details.addTab(self.external_presentations, '対象別通知')
        quest_page = QWidget()
        quest_layout = QVBoxLayout(quest_page)
        quest_layout.addWidget(QLabel(
            'クエスト追加・削除と目標更新の観測順。関連する showevent は追加・削除の行に表示します。'
            '目標の数値は「現在 / 必要」です。'))
        self.quest_flow = QTableWidget(0, 9)
        self.quest_flow.setHorizontalHeaderLabels([
            '順', 'クエスト観測', 'QuestID', 'showevent', '対象NPC', '座標', 'close2後', 'Packet', '目標・進捗'])
        self.quest_flow.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.quest_flow.setSelectionMode(QAbstractItemView.SingleSelection)
        self.quest_flow.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.quest_flow.setColumnWidth(1, 100)
        self.quest_flow.setColumnWidth(3, 120)
        self.quest_flow.setColumnWidth(4, 180)
        self.quest_flow.setColumnWidth(8, 240)
        self.quest_flow.itemDoubleClicked.connect(lambda _: self.jump_quest_link())
        quest_layout.addWidget(self.quest_flow)
        quest_actions = QHBoxLayout()
        load_reference = QPushButton('クエスト資料の Lua を開く…')
        load_reference.clicked.connect(self.load_quest_reference)
        quest_actions.addWidget(load_reference)
        draft_rule = QPushButton('questinfo 条件の下書き…')
        draft_rule.clicked.connect(self.edit_questinfo_draft)
        quest_actions.addWidget(draft_rule)
        quest_actions.addStretch()
        quest_layout.addLayout(quest_actions)
        self.quest_reference_view = QPlainTextEdit()
        self.quest_reference_view.setReadOnly(True)
        self.quest_reference_view.setMaximumHeight(130)
        self.quest_flow.itemSelectionChanged.connect(self.show_quest_reference)
        quest_layout.addWidget(self.quest_reference_view)
        details.addTab(quest_page, 'クエスト')
        self.event_trials = EventTrialPanel(store, show_source)
        review_page = QWidget()
        review_layout = QVBoxLayout(review_page)
        review_layout.addWidget(QLabel('統合除外の確認一覧。開始操作・条件・欠けた本文は補完しません。'))
        self.review_table = QTableWidget(0, 5)
        self.review_table.setHorizontalHeaderLabels(['会話', 'NPC / マップ', '状態', '統合除外理由', '根拠Packet'])
        self.review_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.review_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.review_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.review_table.setColumnWidth(1, 220)
        self.review_table.setColumnWidth(3, 170)
        self.review_table.cellDoubleClicked.connect(self.open_review)
        review_layout.addWidget(self.review_table)
        review_button = QPushButton('選択項目の会話・先頭根拠を開く')
        review_button.clicked.connect(self.open_review)
        review_layout.addWidget(review_button)
        details.addTab(review_page, '統合除外の確認')
        details.addTab(self.evidence, '根拠JSON')
        split.addWidget(details)
        self.code.setMinimumHeight(100)
        details.setMinimumHeight(180)
        split.setStretchFactor(0,2)
        split.setStretchFactor(1,3)
        split.setSizes([260,360])
        layout.addWidget(split,1)

    def refresh(self):
        if self._refreshed_store is self.store and self.revision == self.store.revision:
            return
        if self._refreshed_store is not self.store:
            self._cancel_merge_worker()
            self._merge_key = None
            self._merge_report = None
        selected = self.selection.currentIndex()
        self.selection.blockSignals(True)
        self.selection.clear()
        for item in self.store.sessions:
            name = item.npc.get('name') or f'NPC {item.actor_id}'
            self.selection.addItem(f'会話 {item.id} · {name} · {item.status}')
        self.selection.setCurrentIndex(max(0, min(selected, len(self.store.sessions) - 1)))
        self.selection.blockSignals(False)
        self.revision = self.store.revision
        self._refreshed_store = self.store
        self.caption.setText('Auriga会話候補。起因・変数判定は生成対象外。'
                             f' 会話 {len(self.store.sessions)}件 / 解析問題 {self.store.issue_count}件（JSONに記録）')
        self.refresh_selected()
        self.refresh_review()

    def refresh_review(self):
        # Queue generation needs references only, not another deep copy of all
        # dialogue/resource evidence on each live refresh.
        report = self.merged_report()
        if report is None:
            self.review_table.setRowCount(0)
            return
        conversations = (dict(capture_session=item.capture_session, id=item.id, actor_id=item.actor_id,
                              npc=item.npc, status=item.status, observed_open=item.observed_open,
                              steps=item.steps) for item in self.store.sessions)
        rows = build_review_queue(conversations, report)
        labels = {'open_unobserved': '開始操作未観測', 'conversation_incomplete': '取消し・中断・未完了',
                  'npc_identity_incomplete': 'NPC識別情報不足', 'observation_quality': '観測品質の要確認',
                  'reply_or_layout_conflict': '応答・構造の不一致', 'step_capacity': 'ステップ上限',
                  'timeout_prefix_unmatched': '未応答終了の前方一致なし',
                  'timeout_additional_evidence_review': '未応答終了の追加観測を要確認',
                  'semantic_capacity': '意味データ上限', 'node_capacity': '統合ノード上限'}
        self.review_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = [row['conversation_id'], f'{row["npc_name"] or row["actor_id"]} / {row["map_name"] or "不明"}',
                      {'closed': '終了', 'cancelled': '取消し', 'interrupted': '中断',
                       'map_changed': 'マップ移動'}.get(row['status'], row['status']),
                      labels.get(row['reason'], row['reason']),
                      f'{row["first_packet_index"]}〜{row["last_packet_index"]}']
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setData(Qt.UserRole, row)
                cell.setToolTip(json.dumps(row, ensure_ascii=False))
                self.review_table.setItem(index, column, cell)

    def open_review(self, *args):
        row = self.review_table.currentRow()
        cell = self.review_table.item(row, 0) if row >= 0 else None
        if cell is None:
            return
        reference = cell.data(Qt.UserRole)
        index = next((i for i, item in enumerate(self.store.sessions)
                      if item.capture_session == reference['capture_session']
                      and item.id == reference['conversation_id']), None)
        if index is None:
            return
        self.selection.setCurrentIndex(index)
        if reference['first_packet_index'] is not None:
            self.show_source(reference['first_packet_index'])

    def selected(self):
        index = self.selection.currentIndex()
        return self.store.sessions[index] if 0 <= index < len(self.store.sessions) else None

    def renderer(self):
        from reconstruction.identity_protection import identity_from_player
        window = self.window()
        players = getattr(window, 'players', None)
        item = self.selected()
        state = None
        if players is not None and item is not None:
            flow = item.flow_id
            state = players.states.get((item.capture_session, flow))
            if state is None:
                state = players.states.get((0, flow))
        indent = None
        if hasattr(window, 'script_indent'):
            from storage.user_settings import indent_value
            indent = indent_value(window.script_indent.currentData())
        path = None
        if hasattr(window, 'emulator_target'):
            from reconstruction.emulator_profiles import profile
            path = profile('dialogue.json', window.emulator_target())
        return AurigaRenderer(path, identity=identity_from_player(state), indent=indent)

    def json_state(self):
        item=self.selected()
        return (self.store,self.store.revision,id(item),tuple(sorted(self.store.source_refs.items())),self.merge_checkbox.isChecked())

    def ensure_json_current(self):
        # Packet ingestion may precede the regular view refresh. Rebuild both the
        # timeline and conversation source before materializing a stale document.
        if self._json_state!=self.json_state():
            if self._refreshed_store is not self.store or self.revision!=self.store.revision:
                self.refresh()
            else:self.refresh_selected()

    def refresh_selected(self, *args):
        self._json_state=self.json_state()
        self.timing_comparison.set_conversation(self.selected())
        self.event_trials.check_revision()
        self.presentations.set_document(presentation_document_key(self.store),lambda store=self.store:dict(
            observations=store.presentation_observations,
            quest_observations=store.quest_observations, quest_dropped=store.quest_dropped,
            progress_observations=store.progress.snapshot(),
            dropped=store.presentation_dropped, script_commands=store.commands.observations,
            script_command_dropped=store.commands.dropped,
            note='入力待ち中・会話外を含む観測。会話が原因とは未確定。命令生成は種別ごとの条件に従い、元の受信順序はこの欄に保持します。'))
        item = self.selected()
        if item is None:
            self.external_presentations.set_conversation(None)
            self.code.clear()
            self.evidence.clear()
            self.timeline.setRowCount(0)
            self.quest_flow.setRowCount(0)
            self.resource_adoption.blockSignals(True)
            self.resource_adoption.setRowCount(0)
            self.resource_adoption.blockSignals(False)
            self.merge_status.clear()
            return
        timing = build_timeline(item, self.store.source_refs.get(item.capture_session, ''),
            player_notifications=index_player_notifications(self.store.presentation_observations))
        evidence_key=(self.store,self.store.revision,id(item),tuple(sorted(self.store.source_refs.items())),self.merge_checkbox.isChecked())
        evidence_document=lambda:dict(conversation=asdict(item),timeline=timing)
        self._fill_resource_adoption(item)
        self.timeline.setRowCount(len(timing['rows']))
        quest_fields = {record['packet_index']: record for record in item.resource_observations
                        if record['kind'].startswith('quest_')}
        item_actions = {record['packet_index']: record for record in item.actions
                        if record['fields'].get('command') in ('getitem','getitem2','delitem')}
        timeout_packets = {step['packet_index'] for step in item.steps if step.get('timeout_suspected')}
        for i, row in enumerate(timing['rows']):
            quest = quest_fields.get(row['packet_index'])
            reference = ''
            action = item_actions.get(row['packet_index']) if row.get('track') == 'conversation_action' else None
            if action:
                args = action['fields']['arguments']
                reference = f'ID={args["item_id"]} / 数量={args["amount"]} / '+item_name(self.names,args['item_id'])+'（品名資料）'
            if quest:
                fields = quest['fields']
                if quest['kind'] == 'quest_count':
                    reference = ' / '.join(quest_reference(self.names,entry['quest_id'])+f': {entry["current_count"]}/{entry["required_count"]}'
                                           for entry in fields['entries'])
                else:
                    reference = quest_reference(self.names,fields['quest_id'])
                    reference += f' / state={fields["state"]}（受信値）' if 'state' in fields else ' / 削除通知'
            if row.get('track') == 'player_notification':
                context={'during_dialogue':'会話中','input_wait':'入力待ち中','close_wait':'close応答待ち中'}.get(row['context'],row['context'])
                reference=f'対象PLAYER {row["actor_id"]} / 会話NPC {row["conversation_actor_id"]} / {context} / '+row['fields']['text']
            values = [row['elapsed_ms'], row['delta_ms'], row['wait_duration_ms'], INTERVAL_LABELS[row['interval']],
                      KIND_LABELS.get(row['kind'], row['kind']), f'0x{row["packet_id"]:04X}',
                      '本人通知・起因未確定' if row.get('track')=='player_notification' else '未応答終了・タイムアウト疑い' if row['packet_index'] in timeout_packets else '要確認' if row['flags'] else '', reference]
            for column, value in enumerate(values):
                cell = QTableWidgetItem('—' if value is None else str(value))
                cell.setData(Qt.UserRole, row['packet_index'])
                if action:
                    cell.setToolTip('名称資料はクライアントIDに対応します。サーバーDBのID一致・会話起因を確定しません。\n'+json.dumps(action['fields'],ensure_ascii=False))
                if quest:
                    cell.setToolTip(json.dumps(quest['fields'], ensure_ascii=False))
                self.timeline.setItem(i, column, cell)
        touch = item.npc.get('touch', {}) if is_touch(item.npc) else {}
        flags = ' / '.join(
            'クリック開始未観測（OnTouch候補・起因未確定）' if flag == 'start_unobserved' and touch
            else QUALITY_LABELS.get(flag, flag) for flag in timing['quality_flags']) or '時刻・応答の対応に問題なし'
        if touch:
            flags += f'\n接触範囲の候補: 半径X={touch["radius_x"]} / Y={touch["radius_y"]}。'
            flags += '範囲は暫定。' if touch.get('range_provisional') else '両軸の観測根拠あり（実装範囲の確定ではありません）。'
            if touch.get('range_basis') == 'walk_minimum_3x3':
                flags += '歩行先は到着を保証しないため、最小3×3セルを使用します。'
        group = self.selected_group()
        touch_trials = []
        if touch:
            if self.merge_checkbox.isChecked() and group and group.get('touch_trial_comparison'):
                touch_trials = group['touch_trial_comparison']
            else:
                identity = npc_identity(item, self.store.source_refs.get(item.capture_session, ''))
                if identity is None:
                    peers = [item]
                else:
                    peers = [peer for peer in self.store.sessions if is_touch(peer.npc)
                             and npc_identity(peer, self.store.source_refs.get(peer.capture_session, '')) == identity]
                touch_trials = compare_conversation_trials(
                    peers, list(self.store.touch_warp_inferences), self.store.source_refs)
            if touch_trials:
                flags += '\n' + format_trial_comparison(touch_trials)
        self.timing_caption.setText(f'入力なし100ms以上: 比較対象 {len(timing["candidates"])}件 / '
                                   f'品質理由で除外 {len(timing["excluded_gaps"])}件。'
                                   f'サーバーのタイマー設定は未確定。通信欠落は未検証。\n{flags}')
        if timing['player_notification_count']:
            self.timing_caption.setText(self.timing_caption.text()+f'\n本人関連通知 {timing["player_notification_count"]}件（観測専用・詳細省略 {timing["player_notification_omitted"]}件）。待ち時間・反復集計には使用しません。')
        evidence_document=lambda:dict(conversation=asdict(item),timeline=timing,touch_trial_comparison=touch_trials)
        self._fill_quest_flow(item, group if self.merge_checkbox.isChecked() else None)
        try:
            self.external_presentations.set_conversation(item, group if self.merge_checkbox.isChecked() else None,
                                                         self.store.source_refs, self.store.presentation_observations,
                is_current=lambda store=self.store,revision=self.store.revision,sources=dict(self.store.source_refs):
                    self.store is store and store.revision==revision and store.source_refs==sources)
            renderer = self.renderer()
            check = group.get('presentation_check') if group else None
            warning = (f'演出不一致 {check["conflicts"]}経路 / 他ユーザー操作等の混入可能性・原因未確定'
                       if check and check['conflicts'] else '')
            if check and check['comparisons'] and not warning:
                consistent = sum(row['status'] == 'consistent_observations' for row in check['comparisons'])
                insufficient = sum(row['status'] == 'insufficient_observations' for row in check['comparisons'])
                warning = f'演出照合: 反復一致 {consistent}経路 / 比較不足 {insufficient}経路（原因未確定）'
            if self.merge_checkbox.isChecked():
                report = self.merged_report()
                if report is None:
                    self.merge_status.setText('統合計算中…（完了後に表示を更新します）')
                    self.evidence.set_document(evidence_key, evidence_document)
                    self.code.setPlainText('統合計算中…')
                    return
                code = renderer.render_merged(group)
                self.merge_status.setText(f'{len(group["contributions"])}会話 / 不一致{len(group["conflicts"])}箇所（時間経過は選択会話）'
                                          if group else 'NPC識別・取得品質・会話の完了状態を確認してください')
                if group is None:
                    key = observation_key(self.store.source_refs.get(item.capture_session, ''), item)
                    excluded = next((row for row in report['excluded']
                        if (row['source_ref'], row['capture_session'], row['conversation_id']) == key), None)
                    if excluded and excluded['reason'] in ('node_capacity', 'semantic_capacity', 'step_capacity'):
                        self.merge_status.setText('統合データの保持上限に到達。根拠JSONを確認してください')
                excluded_rows=report['excluded']
                evidence_document=lambda:dict(conversation=asdict(item),timeline=timing,merged_group=group,
                                              excluded=excluded_rows,touch_trial_comparison=touch_trials)
            else:
                code = renderer.render(item, presentation_check=check)
                self.merge_status.clear()
            if warning:
                self.merge_status.setText((self.merge_status.text() + '\n' + warning).strip())
            if self.merge_checkbox.isChecked() and group and group.get('timeout_normalizations'):
                self.merge_status.setText(self.merge_status.text() + f' / 未応答終了の前方一致 {len(group["timeout_normalizations"])}件')
        except (OSError, ValueError) as exc:
            self.evidence.set_document(evidence_key,evidence_document)
            self.code.setPlainText(f'コード候補を生成できません: {exc}')
            return
        self.evidence.set_document(evidence_key,evidence_document)
        self.code.setPlainText(code)

    def _merge_cache_key(self):
        return (self.store, self.store.revision, tuple(sorted(self.store.source_refs.items())))

    def _merge_inputs(self):
        return [(self.store.source_refs.get(item.capture_session, ''), item)
                for item in self.store.sessions]

    def _apply_merge_report(self, key, report):
        self._merge_key = key
        self._merge_report = report
        self._merge_pending_key = None

    def _cancel_merge_worker(self):
        worker = self._merge_worker
        self._merge_worker = None
        self._merge_pending_key = None
        if worker is None:
            return
        worker.completed.disconnect(self._merge_worker_finished)
        worker.failed.disconnect(self._merge_worker_failed)
        worker.requestInterruption()
        worker.wait(1000)

    def _merge_worker_finished(self, key, report):
        worker = self.sender()
        if worker is not None and worker is self._merge_worker:
            self._merge_worker = None
        if key != self._merge_pending_key or key != self._merge_cache_key():
            # A newer store revision or selection cycle superseded this result.
            return
        self._apply_merge_report(key, report)
        if '統合計算中' in (self.merge_status.text() or ''):
            self.merge_status.clear()
        self.refresh_selected()
        self.refresh_review()

    def _merge_worker_failed(self, key, message):
        worker = self.sender()
        if worker is not None and worker is self._merge_worker:
            self._merge_worker = None
        if key != self._merge_pending_key:
            return
        self._merge_pending_key = None
        self.merge_status.setText(f'統合計算を完了できません: {message}')

    def _start_merge_worker(self, key):
        if self._merge_pending_key == key and self._merge_worker is not None:
            return
        self._cancel_merge_worker()
        self._merge_pending_key = key
        worker = MergeWorker(key, self._merge_inputs(), self.store.touch_warp_inferences, self)
        self._merge_worker = worker
        worker.completed.connect(self._merge_worker_finished)
        worker.failed.connect(self._merge_worker_failed)
        self.merge_status.setText('統合計算中…（完了後に表示を更新します）')
        worker.start()

    def merged_report(self, *, force_sync=False):
        key = self._merge_cache_key()
        if key == self._merge_key and self._merge_report is not None:
            return self._merge_report
        if force_sync or len(self.store.sessions) < self.merge_async_threshold:
            self._cancel_merge_worker()
            self._apply_merge_report(key, build_merged(
                self._merge_inputs(), touch_inferences=list(self.store.touch_warp_inferences)))
            return self._merge_report
        self._start_merge_worker(key)
        return self._merge_report

    def selected_group(self):
        item = self.selected()
        report = self.merged_report()
        if item is None or report is None:
            return None
        key = observation_key(self.store.source_refs.get(item.capture_session, ''), item)
        return next((group for group in report['groups'] if any(
            (reference['source_ref'], reference['capture_session'], reference['conversation_id']) == key
            for reference in group['contributions'])), None)

    def export_protected_paths(self):
        paths = list(self.store.source_refs.values())
        if self.quest_reference_path:
            paths.append(self.quest_reference_path)
        definitions = getattr(self.window(), 'path', None)
        if definitions is not None:
            paths.append(definitions.text())
        return paths

    def save_merged(self):
        try:
            report = deepcopy(self.merged_report(force_sync=True))
            renderer = self.renderer()
            result = dict(report, **renderer.render_groups(report['groups']),
                          source_sessions={str(key): value for key, value in self.store.source_refs.items()},
                          protection_identity=dict(renderer.identity))
            protected = self.export_protected_paths()
            path, _ = QFileDialog.getSaveFileName(self, '統合観測と候補を保存', 'merged-npcs.json', 'JSON (*.json)')
            if path:
                save_observations(path, result, protected)
                if result['generation_errors']:
                    self.merge_status.setText(f'統合JSON保存済み / コード生成を停止した候補 {len(result["generation_errors"])}件')
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, '統合観測を保存できません', str(exc))

    def _fill_resource_adoption(self, item):
        labels = {'zeny': 'Zeny', 'base_exp': 'BaseExp', 'job_exp': 'JobExp',
                  'item_gain': '所持品増加', 'item_loss': '所持品減少', 'map': 'マップ移動'}
        rows = [row for row in item.resource_observations if row['kind'] in labels]
        self.resource_adoption.blockSignals(True)
        self.resource_adoption.setRowCount(len(rows))
        for index, row in enumerate(rows):
            fields = row['fields']
            if row['kind'] == 'zeny':
                summary = (f"残高 {fields['value']} / 差分 {fields['delta']}" if fields['delta_known']
                           else f"残高 {fields['value']} / 差分不明（命令化不可）")
            elif row['kind'] in ('base_exp', 'job_exp'):
                if not fields.get('delta_known'):
                    summary = f"現在 {fields['value']} / 差分不明（命令化不可）"
                elif not fields.get('delta_positive'):
                    summary = f"現在 {fields['value']} / 差分 {fields['delta']}（減少は getexp 化しない）"
                else:
                    summary = f"現在 {fields['value']} / 差分 {fields['delta']}"
            elif row['kind'] == 'map':
                summary = f"{fields['map_name']} ({fields['x']},{fields['y']})"
            else:
                summary = f"ID={fields['item_id']} / 数量={fields['amount']} / Index {fields['index']}"
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            check.setCheckState(Qt.Checked if row.get('adoption_confirmed') else Qt.Unchecked)
            check.setData(Qt.UserRole, row['packet_index'])
            if row['kind'] == 'zeny' and not fields.get('delta_known'):
                check.setFlags(Qt.ItemIsSelectable)
                check.setToolTip('差分不明のZenyは命令候補へ採用できません。')
            if row['kind'] in ('base_exp', 'job_exp') and (
                    not fields.get('delta_known') or not fields.get('delta_positive')):
                check.setFlags(Qt.ItemIsSelectable)
                check.setToolTip('初回読み込み・差分不明・減少は getexp 命令候補へ採用できません。')
            self.resource_adoption.setItem(index, 0, check)
            self.resource_adoption.setItem(index, 1, QTableWidgetItem(labels[row['kind']]))
            self.resource_adoption.setItem(index, 2, QTableWidgetItem(summary))
            self.resource_adoption.setItem(index, 3, QTableWidgetItem(f"0x{row['packet_id']:04X}"))
        self.resource_adoption.blockSignals(False)

    def toggle_resource_adoption(self, cell):
        if cell is None or cell.column() != 0:
            return
        item = self.selected()
        packet_index = cell.data(Qt.UserRole)
        if item is None or packet_index is None:
            return
        try:
            self.store.set_resource_adoption(item, packet_index, cell.checkState() == Qt.Checked)
        except ValueError as exc:
            self.resource_adoption.blockSignals(True)
            cell.setCheckState(Qt.Unchecked)
            self.resource_adoption.blockSignals(False)
            QMessageBox.warning(self, '命令採用を変更できません', str(exc))
            return
        self.revision = -1
        self.refresh_selected()

    def _fill_quest_flow(self, item, group=None):
        from reconstruction.quest_info import quest_flow_rows
        from reconstruction.dialogue import Conversation
        if group is not None:
            conversations = [
                Conversation(**row['conversation']) if isinstance(row['conversation'], dict)
                else row['conversation'] for row in group['contributions']]
        else:
            conversations = [item]
        rows = quest_flow_rows(*conversations, quest_observations=self.store.quest_observations)
        self.quest_flow.setRowCount(len(rows))
        for index, row in enumerate(rows):
            kind = row['quest_kind']
            command = {'quest_add': 'setquest', 'quest_delete': 'delquest', 'quest_count': '目標更新'}[kind]
            objective = ''
            if kind == 'quest_count':
                showevent, coords = '', ''
                jump = row['quest_packet_index']
                packets = f"Q={jump} / {row['layout']}"
                label = 'MOB ID' if row['objective_kind'] == 'mob_class_id' else '目標ID'
                objective = f"{label}={row['objective_id']}"
                if 'objective_index' in row:
                    objective += f" / Index={row['objective_index']}"
                objective += f" / {row['current_count']} / {row['required_count']}"
            elif row.get('linked'):
                showevent = f"{row.get('state')}, {row.get('kind')}"
                coords = f"{row.get('x')}, {row.get('y')}"
                packets = f"Q={row.get('quest_packet_index')} / E={row.get('marker_packet_index')}"
                jump = row.get('marker_packet_index') or row.get('quest_packet_index')
            else:
                showevent, coords = '未関連', ''
                packets = f"Q={row.get('quest_packet_index')}"
                jump = row.get('quest_packet_index')
            values = [
                str(index + 1),
                command,
                quest_reference(self.names, row['quest_id']),
                showevent,
                row.get('target_name') or '',
                coords,
                'はい' if row.get('after_close_reply') else '',
                packets,
                objective,
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.UserRole, jump)
                cell.setData(Qt.UserRole + 1, row['quest_id'])
                cell.setToolTip(json.dumps(row, ensure_ascii=False, sort_keys=True))
                self.quest_flow.setItem(index, column, cell)
        self.show_quest_reference()

    def load_quest_reference(self):
        from reconstruction.quest_reference import load_quest_references
        path, _ = QFileDialog.getOpenFileName(self, 'クエスト資料の Lua を開く', '', 'Lua (*.lua)')
        if not path:
            return
        try:
            self.quest_references = load_quest_references(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, 'クエスト資料を読めません', str(exc))
            return
        self.quest_reference_path = path
        self.show_quest_reference()

    def show_quest_reference(self):
        if not self.quest_reference_path:
            self.quest_reference_view.setPlainText('任意のローカル Lua 資料を開くと、選択中のクエストに対応する説明を表示します。')
            return
        cell = self.quest_flow.item(self.quest_flow.currentRow(), 0)
        reference = self.quest_references.get(cell.data(Qt.UserRole + 1)) if cell else None
        lines = [f'Lua 参照資料（{len(self.quest_references)}件）']
        if reference is None:
            lines.append('資料にあるクエストを選択すると、詳細を表示します。')
        else:
            lines.extend((reference.title, *reference.description))
            lines.extend(f'案内 {name} / {map_name} ({x}, {y})'
                         for name, map_name, x, y in reference.navigation)
            if reference.item_ids:
                lines.append('説明に登場するアイテムID ' + ', '.join(map(str, reference.item_ids)))
        self.quest_reference_view.setPlainText('\n'.join(lines))

    def edit_questinfo_draft(self):
        from reconstruction.quest_reference import (
            QUESTINFO_COMPARISON_OPERATORS, load_questinfo_draft, questinfo_comparison,
            questinfo_draft_document, questinfo_rules_draft, quest_status_conditions,
        )
        if self.questinfo_draft_store is not self.store:
            self.questinfo_drafts.clear()
            self.questinfo_draft_store = self.store
        conversation = self.selected()
        draft_key = (conversation.capture_session, conversation.flow_id, conversation.id) if conversation else None
        saved_rules = self.questinfo_drafts.get(draft_key, ())
        dialog = QDialog(self)
        dialog.setWindowTitle('questinfo 条件と登録順の下書き')
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('上から順に登録し、最初に成立したルールを使います。条件式の空欄は常に成立します。'))
        layout.addWidget(QLabel(
            '条件式は Auriga 8d3d850e を基準に確認します。関数は checkquest / countitem / '
            'getvariableofnpc / getelementofarray に対応します。'))
        selected = self.quest_flow.currentRow()
        selected_cell = self.quest_flow.item(selected, 0) if selected >= 0 else None
        quest_id = selected_cell.data(Qt.UserRole + 1) if selected_cell else None
        if selected_cell:
            evidence = QPlainTextEdit()
            evidence.setReadOnly(True)
            evidence.setMaximumHeight(100)
            cells = [self.quest_flow.item(selected, column) for column in (1, 2, 3, 7, 8)]
            evidence.setPlainText('観測: ' + ' / '.join(cell.text() for cell in cells if cell and cell.text())
                                  + '\n' + self.quest_reference_view.toPlainText())
            layout.addWidget(evidence)
        rules = QTableWidget(0, 3)
        rules.setHorizontalHeaderLabels(['アイコン（QTYPE_）', '色（QMARK_）', '条件式'])
        rules.horizontalHeader().setStretchLastSection(True)
        rules.setColumnWidth(0, 155)
        rules.setColumnWidth(1, 155)
        rules.setSelectionBehavior(QAbstractItemView.SelectItems)
        rules.setSelectionMode(QAbstractItemView.SingleSelection)
        def set_rule_values(values):
            was_blocked = rules.blockSignals(True)
            rules.clearContents()
            rules.setRowCount(max(1, len(values)))
            for row, fields in enumerate(values):
                for column, value in enumerate(fields):
                    if value:
                        rules.setItem(row, column, QTableWidgetItem(value))
            rules.setCurrentCell(0, 0)
            rules.blockSignals(was_blocked)

        set_rule_values(saved_rules)
        layout.addWidget(rules)

        def add_condition(clause):
            row = rules.currentRow()
            if row < 0:
                return
            cell = rules.item(row, 2)
            current = cell.text().strip() if cell else ''
            combined = f'({current}) && ({clause})' if current else clause
            rules.setItem(row, 2, QTableWidgetItem(combined))
            rules.setCurrentCell(row, 2)

        quest_conditions = quest_status_conditions(quest_id)
        if quest_conditions:
            quest_choices = QComboBox()
            for label, clause in quest_conditions:
                quest_choices.addItem(label, clause)
            quest_insert = QPushButton('checkquest 条件を AND で追加')
            quest_insert.clicked.connect(lambda: add_condition(quest_choices.currentData()))
            quest_actions = QHBoxLayout()
            quest_actions.addWidget(quest_choices, 1)
            quest_actions.addWidget(quest_insert)
            layout.addLayout(quest_actions)

        reference = self.quest_references.get(quest_id)
        item_ids = [item_id for item_id in reference.item_ids if 0 < item_id < 2 ** 31] if reference else []
        if item_ids:
            item_choices = QComboBox()
            for item_id in item_ids:
                item_choices.addItem(f'ID={item_id}', item_id)
            quantity = QSpinBox()
            quantity.setRange(1, 2 ** 31 - 1)
            item_insert = QPushButton('countitem 条件を AND で追加')
            item_insert.clicked.connect(lambda: add_condition(
                f'countitem({item_choices.currentData()}) >= {quantity.value()}'))
            item_actions = QHBoxLayout()
            item_actions.addWidget(QLabel('資料のアイテム'))
            item_actions.addWidget(item_choices, 1)
            item_actions.addWidget(QLabel('必要数（手入力）'))
            item_actions.addWidget(quantity)
            item_actions.addWidget(item_insert)
            layout.addLayout(item_actions)

        comparison = QHBoxLayout()
        variable = QLineEdit('BaseLevel')
        variable.setPlaceholderText('数値変数名')
        comparison.addWidget(QLabel('数値比較'))
        comparison.addWidget(variable, 1)
        operator = QComboBox()
        operator.addItems(QUESTINFO_COMPARISON_OPERATORS)
        comparison.addWidget(operator)
        threshold = QLineEdit()
        threshold.setPlaceholderText('比較値（整数）')
        comparison.addWidget(threshold)
        npc_name = QLineEdit()
        npc_name.setPlaceholderText("NPC 名（'変数のみ）")
        comparison.addWidget(npc_name, 1)
        comparison_insert = QPushButton('比較条件を AND で追加')
        comparison.addWidget(comparison_insert)
        layout.addLayout(comparison)

        actions = QHBoxLayout()
        layout.addLayout(actions)
        layout.addWidget(QLabel('既存の OnInit に貼り付けるコード'))
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        layout.addWidget(preview)
        copy_button = QPushButton('コードをコピー')
        copy_button.clicked.connect(lambda: QApplication.clipboard().setText(preview.toPlainText()))
        file_actions = QHBoxLayout()
        layout.addLayout(file_actions)
        file_actions.addWidget(copy_button)
        status = QLabel()
        status.setWordWrap(True)
        layout.addWidget(status)

        def add_comparison():
            try:
                value = int(threshold.text())
            except ValueError:
                status.setText('比較値を整数で入力してください。')
                return
            try:
                clause = questinfo_comparison(variable.text(), operator.currentText(),
                                              value, npc_name.text())
            except ValueError as exc:
                status.setText(str(exc))
                return
            add_condition(clause)

        comparison_insert.clicked.connect(add_comparison)

        def rule_values():
            values = []
            for row in range(rules.rowCount()):
                cells = [rules.item(row, column) for column in range(3)]
                values.append(tuple(cell.text() if cell else '' for cell in cells))
            return tuple(values)

        def update():
            try:
                code, shadowed = questinfo_rules_draft(rule_values())
                preview.setPlainText(code)
                copy_button.setEnabled(bool(code))
                numbers = ', '.join(map(str, shadowed))
                status.setText(f'ルール {numbers} は上の無条件ルールより後にあるため成立判定されません。'
                               if shadowed else '')
            except ValueError as exc:
                preview.clear()
                copy_button.setEnabled(False)
                status.setText(str(exc))

        def save_draft():
            path, _ = QFileDialog.getSaveFileName(dialog, 'questinfo 下書きを保存',
                                                 'questinfo-draft.json', 'JSON (*.json)')
            if path:
                try:
                    document = questinfo_draft_document(rule_values())
                    save_observations(path, document, self.export_protected_paths())
                except (OSError, ValueError) as exc:
                    QMessageBox.warning(dialog, '下書きを保存できません', str(exc))

        def open_draft():
            path, _ = QFileDialog.getOpenFileName(dialog, 'questinfo 下書きを開く', '', 'JSON (*.json)')
            if not path:
                return
            try:
                values = load_questinfo_draft(path)
            except (OSError, ValueError, RecursionError) as exc:
                QMessageBox.warning(dialog, '下書きを開けません', str(exc))
                return
            current = rule_values()
            if values == current:
                return
            if any(any(row) for row in current):
                answer = QMessageBox.question(
                    dialog, '下書きの置き換え', '現在のルールをファイルの内容で置き換えますか？',
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if answer != QMessageBox.Yes:
                    return
            set_rule_values(values)
            update()

        for label, callback in (('下書き JSON を保存…', save_draft), ('下書き JSON を開く…', open_draft)):
            button = QPushButton(label)
            button.clicked.connect(callback)
            file_actions.addWidget(button)
        file_actions.addStretch()

        def add_rule():
            row = rules.rowCount()
            rules.insertRow(row)
            rules.setCurrentCell(row, 0)
            update()

        def remove_rule():
            if rules.currentRow() >= 0:
                rules.removeRow(rules.currentRow())
                update()

        def move_rule(offset):
            row, column = rules.currentRow(), rules.currentColumn()
            target = row + offset
            if row < 0 or not 0 <= target < rules.rowCount():
                return
            rules.blockSignals(True)
            for index in range(3):
                before = rules.takeItem(row, index)
                after = rules.takeItem(target, index)
                if after is not None:
                    rules.setItem(row, index, after)
                if before is not None:
                    rules.setItem(target, index, before)
            rules.setCurrentCell(target, column)
            rules.blockSignals(False)
            update()

        for label, callback in (
            ('追加', add_rule), ('削除', remove_rule),
            ('上へ', lambda: move_rule(-1)), ('下へ', lambda: move_rule(1)),
        ):
            button = QPushButton(label)
            button.clicked.connect(callback)
            actions.addWidget(button)
        actions.addStretch()
        rules.itemChanged.connect(update)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        update()
        dialog.resize(740, 500)
        dialog.exec()
        values = rule_values()
        if any(any(row) for row in values):
            self.questinfo_drafts[draft_key] = values
        else:
            self.questinfo_drafts.pop(draft_key, None)
        dialog.deleteLater()

    def jump_quest_link(self):
        row = self.quest_flow.currentRow()
        if row >= 0 and self.quest_flow.item(row, 0):
            self.show_source(self.quest_flow.item(row, 0).data(Qt.UserRole))

    def _external_adoption_changed(self):
        self.revision = -1
        self.refresh_selected()

    def jump(self):
        item = self.selected()
        row = self.timeline.currentRow()
        if row >= 0 and self.timeline.item(row, 0):
            self.show_source(self.timeline.item(row, 0).data(Qt.UserRole))
            return
        quest_row = self.quest_flow.currentRow()
        if quest_row >= 0 and self.quest_flow.item(quest_row, 0):
            self.show_source(self.quest_flow.item(quest_row, 0).data(Qt.UserRole))
            return
        if item and item.steps:
            self.show_source(item.steps[0]['packet_index'])

    def save(self, as_json):
        item = self.selected()
        if item is None and not as_json:
            return
        try:
            renderer = self.renderer() if not as_json else None
            result = (deepcopy(self.store.snapshot()) if as_json else
                      renderer.render_merged(self.selected_group()) if self.merge_checkbox.isChecked() else
                      renderer.render(item, presentation_check=(self.selected_group() or {}).get('presentation_check')))
            protected = self.export_protected_paths()
            path, _ = QFileDialog.getSaveFileName(self, '会話を保存',
                                                 'dialogues.json' if as_json else f'conversation-{item.id}.txt')
            if path:
                if as_json:
                    save_observations(path, result, protected)
                else:
                    save_observation_text(path, result, protected)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, '保存できません', str(exc))

    def save_npc_file(self):
        item = self.selected()
        if item is None:
            return
        try:
            group = self.selected_group()
            if self.merge_checkbox.isChecked() and group is None:
                raise ValueError('統合対象の会話を選択してください。')
            text = self.renderer().render_npc_file(item, group if self.merge_checkbox.isChecked() else None,
                                                  (group or {}).get('presentation_check'))
            protected = self.export_protected_paths()
            path, _ = QFileDialog.getSaveFileName(self, '配置付きNPC編集用候補を保存',
                                                 f'npc-conversation-{item.id}.txt', 'NPC script (*.txt)')
            if path:
                save_observation_text(path, text, protected)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, 'NPC候補を保存できません', str(exc))
