<script def>
{
  "navigationBarTitleText": "Dual PoC",
  "description": "Home: choose AI Agent (voice, server LLM), Inventory, Meal Analysis, Meal Diary, Device User Guide or Field Work Log. Shows the real connection state (LOCAL DEMO / SERVER connected / offline / auth failed), decided by /health and an authenticated read, never by configuration alone."
}
</script>

<script setup>
import wx from 'wx';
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
  },

  onLoad() {
    const t = strings();
    this.setData({ t, mode: isServerConfigured() ? 'SERVER' : 'LOCAL', modeText: t.connChecking });
  },

  onShow() {
    return this.recheck();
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
  },

  openAgent() {
    this.go('/pages/agent/agent');
  },

  openInventory() {
    this.go('/pages/inventory/inventory');
  },

  openMeal() {
    this.go('/pages/meal/meal');
  },

  openDiary() {
    this.go('/pages/diary/diary');
  },

  openGuide() {
    this.go('/pages/guide/guide');
  },

  openWorklog() {
    this.go('/pages/worklog/worklog');
  },

  go(url) {
    this.setData({ navError: '' });
    wx.navigateTo({
      url,
      fail: (res) => this.setData({ navError: (res && res.errMsg) || 'navigate failed' }),
    });
  },
};
</script>

<page>
  <view class="screen">
    <text class="title">{{t.appTitle}}</text>
    <text class="mode">{{modeText}}</text>
    <text class="hint" ink:if="{{connState === 'LOCAL'}}">{{t.localHint}}</text>
    <button class="small" ink:if="{{connState !== 'LOCAL' && connState !== 'CONNECTED'}}" bindtap="recheck">{{t.recheck}}</button>
    <view class="menu">
      <button class="item" bindtap="openAgent">{{t.agent}}</button>
      <button class="item" bindtap="openInventory">{{t.inventory}}</button>
      <button class="item" bindtap="openMeal">{{t.meal}}</button>
      <button class="item" bindtap="openDiary">{{t.diary}}</button>
      <button class="item" bindtap="openGuide">{{t.guide}}</button>
      <button class="item" bindtap="openWorklog">{{t.worklog}}</button>
    </view>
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
  flex-direction: column;
  gap: 12px;
  margin-top: 12px;
}
.item {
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
