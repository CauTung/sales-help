/**
 * WGT LinkedIn Prospecting Agent — Google Sheets Menu Trigger
 *
 * Hướng dẫn cài đặt (chỉ làm 1 lần):
 * 1. Mở Google Sheet -> Extensions -> Apps Script -> dán toàn bộ file này vào Code.gs -> Save.
 * 2. Vào Project Settings -> Script Properties -> thêm 3 biến:
 *    - GITHUB_TOKEN : Fine-grained PAT chỉ cấp quyền "Actions: Read and write" cho đúng repo private
 *    - GITHUB_OWNER : Username hoặc tên organization trên GitHub
 *    - GITHUB_REPO  : Tên repository (ví dụ: wgt-linkedin-agent)
 * 3. Reload lại Google Sheet sẽ thấy menu "🤖 WGT LinkedIn".
 */

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('🤖 WGT LinkedIn')
    .addItem('✉️ Soạn tin Follow-up (các dòng Accepted)', 'triggerFollowUp')
    .addItem('🔍 Tìm thêm Prospect mới ngay (theo Config)', 'triggerDiscover')
    .addSeparator()
    .addItem('📖 Mở tab Hướng dẫn', 'openGuideTab')
    .addToUi();
}

function openGuideTab() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName('Hướng dẫn');
  if (sheet) {
    ss.setActiveSheet(sheet);
  } else {
    SpreadsheetApp.getUi().alert('⚠️ Không tìm thấy tab "Hướng dẫn". Hãy chạy init-sheet để khởi tạo.');
  }
}

function triggerFollowUp() {
  triggerGitHubWorkflow('followup');
}

function triggerDiscover() {
  triggerGitHubWorkflow('discover');
}

function triggerGitHubWorkflow(mode) {
  const props = PropertiesService.getScriptProperties();
  const token = (props.getProperty('GITHUB_TOKEN') || '').trim();
  const owner = (props.getProperty('GITHUB_OWNER') || '').trim();
  const repo = (props.getProperty('GITHUB_REPO') || '').trim();
  const workflowFile = 'prospect.yml';

  const ui = SpreadsheetApp.getUi();
  if (!token || !owner || !repo) {
    ui.alert('❌ Thiếu cấu hình Script Properties (GITHUB_TOKEN, GITHUB_OWNER, GITHUB_REPO).');
    return;
  }

  const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflowFile}/dispatches`;
  const payload = {
    ref: 'main',
    inputs: { mode: mode }
  };

  const options = {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/vnd.github+json'
    },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  };

  const res = UrlFetchApp.fetch(url, options);

  if (res.getResponseCode() === 204) {
    ui.alert('✅ Đã kích hoạt thành công! Dữ liệu sẽ tự cập nhật vào bảng sau khoảng 2–5 phút.');
  } else {
    ui.alert('❌ Lỗi kích hoạt (' + res.getResponseCode() + '): ' + res.getContentText());
  }
}
