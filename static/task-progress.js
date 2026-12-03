"use strict";

function progressSection(task) {
  const percent = Math.max(0, Math.min(100, Number(task.progress) || 0));
  return `<section class="modal-section task-progress-section">
    <h3>任务进度 · ${percent}%</h3>
    <div class="progress" role="progressbar" aria-label="当前进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><div class="progress-inner blue" style="width:${percent}%"></div></div>
    ${canEdit(task) && !['已完成','已取消'].includes(task.status) ? `<form id="progress-form" class="task-progress-form" enctype="multipart/form-data">
      <input name="version" type="hidden" value="${Number(task.version)}">
      <div class="progress-edit-row"><label>手动设置进度 <input type="range" name="progress_slider" min="0" max="100" step="1" value="${percent}"></label><label>百分比 <input type="number" name="progress" min="0" max="100" step="1" value="${percent}" required></label></div>
      <p class="field-help">100% 即已完成。${task.status === '已完成' ? '填写低于 100% 的实际进度会重新打开任务。' : '未开始任务提交大于 0% 的进度后自动开始。'}</p>
      <label>进度备注（完成了什么工作）<textarea name="note" rows="3" maxlength="2000" placeholder="例如：完成电机驱动联调、通过实车测试…"></textarea></label>
      <label>附图（可选，最多 5 张）<input type="file" name="files" accept="image/png,image/jpeg,image/webp" multiple></label>
      <div class="progress-draft" data-pwa-draft-controls hidden>
        <small data-pwa-draft-files></small><small data-pwa-draft-message role="status"></small>
        <button type="button" class="btn ghost sm" data-pwa-draft-remove-files hidden>移除图片</button>
        <button type="button" class="btn ghost sm" data-pwa-draft-discard hidden>清空草稿</button>
      </div>
      <div class="progress-submit"><button type="submit" class="btn primary">提交进度记录</button><p class="form-message" role="alert"></p></div>
    </form>` : `<p class="muted">${task.status === '已取消' ? '已取消任务请先在设置中明确重新打开并填写实际进度。' : '仅负责人、参与成员或超级管理员可更新进度。'}</p>`}
    <div id="task-progress-list" class="progress-timeline"><p class="empty">正在加载进度记录…</p></div>
  </section>`;
}

function bindTaskProgress(task, generation, navigation = {}) {
  const form = document.getElementById("progress-form");
  if (!form) return;
  const slider = form.elements.progress_slider, number = form.elements.progress;
  const syncSlider = () => {
    if (number.value !== "" && Number(number.value) >= 0 && Number(number.value) <= 100) slider.value = number.value;
  };
  slider.addEventListener("input", () => {
    number.value = slider.value;
    number.dispatchEvent(new Event("input", {bubbles: true}));
  });
  number.addEventListener("input", syncSlider);
  const draft = window.XTYFDrafts?.bind(form, {
    collection: "task-progress", key: String(task.id), fields: ["progress", "note"], fileField: "files",
    maxFiles: 5, maxBytes: 10 * 1024 * 1024, version: Number(task.version), title: task.title, onRestore: syncSlider,
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    if (button.disabled || form.inert) return;
    const message = form.querySelector(".form-message");
    form.inert = button.disabled = true;
    try {
      const revisions = await draft?.submitted();
      if (!taskModalActive(form, generation, task.id)) return;
      const files = draft ? draft.files() : form.elements.files.files;
      if (files.length > 5) { message.textContent = "一次最多 5 张图片"; return; }
      if (!form.checkValidity()) { message.textContent = "请填写 0～100 的整数进度"; return; }
      const data = new FormData(form);
      data.delete("progress_slider");
      data.delete("files");
      for (const file of files) data.append("files", file, file.name);
      message.textContent = "正在保存进度…";
      const result = await api(`/api/task/${Number(task.id)}/progress`, data);
      if (result?.ok) await draft?.removeSubmitted(revisions).catch(() => {});
      if (!taskModalActive(form, generation, task.id)) return;
      if (result?.ok) await finishTaskModalUpdate(form, generation, task.id, navigation);
      else message.textContent = (result?.httpStatus === 409 ? "版本冲突，请关闭任务并刷新：" : "") + (result?.error || "保存失败");
    } finally {
      form.inert = button.disabled = false;
    }
  });
  return draft?.destroy;
}

async function loadTaskProgress(task, generation) {
  const box = document.getElementById("task-progress-list");
  if (!box) return;
  const result = await api(`/api/task/${Number(task.id)}/progress`);
  if (!taskModalActive(box, generation, task.id)) return;
  if (!result?.ok) {
    box.innerHTML = `<p class="form-message">${esc(result?.error || "加载进度记录失败")}</p>`;
    return;
  }
  box.innerHTML = (result.updates || []).map((entry) => `<article class="progress-entry">
    <div class="progress-entry-head"><strong>${Number(entry.progress)}% · ${esc(entry.actor_name)}</strong><time>${esc(entry.created_at)}</time></div>
    ${entry.note ? `<p class="progress-entry-note">${esc(entry.note)}</p>` : ""}
    ${(entry.images || []).length ? `<div class="progress-entry-images">${entry.images.map((file) => `<a href="${esc(file.url)}" data-image-preview data-image-name="${esc(file.name)}" aria-label="查看进度图片"><img src="${esc(file.url)}" alt="${esc(file.name)}" loading="lazy"></a>`).join("")}</div>` : ""}
  </article>`).join("") || '<p class="empty">还没有进度记录，可以提交第一条。</p>';
}
