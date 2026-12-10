<script def>
{
  "navigationBarTitleText": "Dual PoC",
  "description": "Home: choose AI Agent (voice, server LLM), Inventory, Meal Analysis, Meal Diary, Device User Guide or Field Work Log. Shows the real connection state (LOCAL DEMO / SERVER connected / offline / auth failed), decided by /health and an authenticated read, never by configuration alone."
}
</script>

<script setup>
import wx from 'wx';
import { CONFIG } from '../../lib/config.js';
import { recognizeOnce } from '../../lib/device.js';
import { stepSelection, acceptEnter } from '../../lib/glass-keys.js';
import { routeHomeSpeech } from '../../lib/voice-router.js';

const destinations = [
  ['inventory', '/pages/inventory/inventory', /^(재고( ?관리)?|inventory)$/i],
  ['scanQr', '/pages/inventory/inventory?focus=qr', /^(qr( ?(스캔|촬영))?|큐알( ?(스캔|촬영))?|scan qr)$/i],
  ['meal', '/pages/meal/meal', /^(식단 ?분석|식사 ?분석|meal analysis)$/i],
  ['diary', '/pages/diary/diary', /^(식사 ?일지|meal diary)$/i],
  ['guide', '/pages/guide/guide', /^(의료기기( ?(사용 ?)?가이드)?|사용 ?가이드|device user guide)$/i],
  ['worklog', '/pages/worklog/worklog', /^((현장 ?)?업무 ?일지|field work log)$/i],
  // LLM agent (PR #6): last, so the RV101 menu order and its tests stay as they were
  ['agent', '/pages/agent/agent', /^((ai ?|에이 ?아이 ?)?에이전트|ai ?agent|agent)$/i],
];

import { isServerConfigured } from '../../lib/api-client.js';
import { checkConnection, connectionText } from '../../lib/connection.js';
import { strings } from '../../lib/i18n.js';

export default {
  data: {
    t: {},
    mode: 'LOCAL',
    modeText: '',
    connState: 'CHECKING',
    checking: false,
    navError: '',
    selected: 0,
    menuLabel: '',
    voiceStatus: '',
  },

  onLoad() {
    const t = strings();
    this.setData({ t, menuLabel: t.inventory, mode: isServerConfigured() ? 'SERVER' : 'LOCAL', modeText: t.connChecking });
  },

  onShow() {
    this.navigating = false;
    return this.recheck();
  },

  onHide() { this.cancelVoice(); },
  onUnload() { this.cancelVoice(); },

  cancelVoice() {
    const cancel = this.stopVoice;
    this.stopVoice = null;
    if (cancel) {
      cancel();
      this.setData({ voiceStatus: '' });
    }
  },

  menuOptions() {
    const options = destinations.map(([label, url]) => [this.data.t[label], url]);
    options.push([this.data.t.voice, 'voice'], [this.data.t.diag, '/pages/diag/diag']);
    if (!['LOCAL', 'CONNECTED', 'CHECKING'].includes(this.data.connState)) {
      options.push([this.data.t.recheck, 'recheck']);
    }
    return options;
  },

  moveSelection(direction) {
    const options = this.menuOptions();
    const selected = stepSelection(this.data.selected, direction, options.length);
    this.setData({ selected, menuLabel: options[selected][0] });
  },

  previous() { this.moveSelection(-1); },
  next() { this.moveSelection(1); },

  activate() {
    const options = this.menuOptions();
    const [, action] = options[this.data.selected] || options[0];
    if (action === 'voice') return this.voice();
    if (action === 'recheck') return this.recheck();
    return this.go(action);
  },

  onKeyUp(event) {
    if (!event) return;
    if (event.code === 'ArrowUp' || event.code === 'ArrowDown') {
      event.preventDefault();
      this.moveSelection(event.code === 'ArrowUp' ? -1 : 1);
    } else if (event.code === 'Enter') {
      event.preventDefault();
      if (acceptEnter(this)) return this.activate();
    } else if (event.code === 'Backspace' && this.stopVoice) {
      event.preventDefault();
      this.cancelVoice();
    }
  },

  async voice() {
    if (this.stopVoice || this.navigating) return;
    const { t } = this.data;
    let cancel;
    this.setData({ voiceStatus: t.listening });
    try {
      const text = await recognizeOnce(CONFIG.SPEECH_LANG, 10000, (stop) => {
        cancel = stop;
        this.stopVoice = stop;
      });
      if (this.stopVoice !== cancel) return;
      this.stopVoice = null;
      if (!text) { this.setData({ voiceStatus: t.noSpeech }); return; }
      // the whole sentence is kept and handed to the page that does the work (lib/voice-router.js)
      const route = routeHomeSpeech(text, destinations);
      if (route.kind === 'issue') {
        this.setData({ voiceStatus: t.heardLabel + ': ' + text + ' · ' + t.sttNonKorean });
        return;
      }
      this.setData({ voiceStatus: t.heardLabel + ': ' + text + ' · ' + (route.kind === 'agent' ? t.routeAgent : t.routeOpening) });
      this.go(route.url, true);
    } catch (error) {
      if (cancel && this.stopVoice !== cancel) return;
      this.stopVoice = null;
      this.setData({ voiceStatus: t.noSpeech });
    }
  },

  onNetworkStatus(event) {
    if (this.data.connState === 'LOCAL' || !event) return;
    return this.recheck(); // 'online' is not proof of reachability: always re-check for real
  },

  async recheck() {
    if (this.data.checking) return;
    const { t } = this.data;
    this.setData({ checking: true, modeText: t.connChecking });
    const c = await checkConnection();
    this.setData({ checking: false, connState: c.state, modeText: connectionText(c, t) });
    if (this.data.selected >= this.menuOptions().length) this.setData({ selected: 0, menuLabel: t.inventory });
  },

  go(url, keepStatus) {
    if (this.navigating) return;
    this.navigating = true;
    this.cancelVoice();
    this.setData(keepStatus === true ? { navError: '' } : { navError: '', voiceStatus: '' });
    wx.navigateTo({
      url,
      fail: (res) => {
        this.navigating = false;
        this.setData({ navError: (res && res.errMsg) || 'navigate failed' });
      },
    });
  },
};
</script>

<page>
  <view class="screen">
    <text class="title">{{t.appTitle}}</text>
    <text class="mode">{{modeText}}</text>
    <view class="menu">
      <button class="small" bindtap="previous">‹</button>
      <button class="item" bindtap="activate">{{menuLabel}}</button>
      <button class="small" bindtap="next">›</button>
    </view>
    <text class="hint" ink:if="{{voiceStatus}}">{{voiceStatus}}</text>
    <text class="error" ink:if="{{navError}}">! {{navError}}</text>
  </view>
</page>

<style>
.screen {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  padding: 12px 16px;
  box-sizing: border-box;
  background-color: #000000;
  gap: 8px;
}
.title {
  color: #40ff5e;
  font-size: 22px;
  line-height: 26px;
  font-weight: 500;
}
.mode {
  color: rgba(64, 255, 94, 0.72);
  font-family: monospace;
  font-size: 13px;
  line-height: 18px;
}
.hint {
  color: rgba(64, 255, 94, 0.48);
  font-size: 12px;
  line-height: 16px;
}
.menu {
  display: flex;
  flex-direction: row;
  gap: 6px;
}
.item {
  flex: 1;
  color: rgba(64, 255, 94, 0.72);
  font-size: 18px;
  line-height: 24px;
  padding: 10px 12px;
  border: 1px solid rgba(64, 255, 94, 0.48);
  border-radius: 6px;
  background-color: #000000;
}
.item:focus {
  color: #40ff5e;
  border: 2px solid #40ff5e;
  background-color: rgba(64, 255, 94, 0.12);
}
.small {
  color: rgba(64, 255, 94, 0.72);
  font-size: 13px;
  line-height: 18px;
  padding: 4px 10px;
  border: 1px solid rgba(64, 255, 94, 0.48);
  border-radius: 4px;
}
.small:focus {
  color: #40ff5e;
  border: 2px solid #40ff5e;
}
.error {
  color: #40ff5e;
  font-size: 12px;
  line-height: 16px;
}
</style>
