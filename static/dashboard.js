"use strict";

// Personal tasks come first; each group keeps the existing urgency ranking.
const DASHBOARD_TEAM_TASK_WEIGHT = 4;
function rankDashboardTasks(tasks, memberId, maxCount = 8) {
  const isMine = (task) => taskParticipants(task).includes(Number(memberId));
  return tasks.filter((task) => !isFinishedTask(task))
    .sort((a, b) => Number(isMine(b)) - Number(isMine(a))
      || compareTaskUrgency(a, b, memberId, DASHBOARD_TEAM_TASK_WEIGHT))
    .slice(0, maxCount);
}
function dashboardTaskRow(task) {
  const clarity = document.documentElement?.dataset?.workspaceLayout === "clarity";
  const responsibility = Number(task.owner_id) === Number(state.me.id) ? "我总负责"
    : taskParticipants(task).includes(Number(state.me.id)) ? "我参与" : "团队任务";
  const percent = Math.max(0, Math.min(100, Number(task.progress) || 0));
  const people = taskParticipants(task)
    .map((id) => memberById(id)?.name || `#${id}`).join("、") || "未分配";
  const latest = task.latest_progress;
  const activity = latest
    ? `<span class="ws-task-activity">
        <span class="ws-task-activity-head">近期动态 · ${esc(latest.actor_name || "成员")} · ${esc(latest.created_at || "")}</span>
        <span class="ws-task-activity-note">${esc(latest.note || `更新进度至 ${Number(latest.progress) || 0}%`)}</span>
        ${(latest.image_ids || []).slice(0, 2).map((id) =>
          `<span class="ws-task-activity-image"><img src="/api/task/${Number(task.id)}/attachments/${Number(id)}" alt="进度截图" loading="lazy"></span>`,
        ).join("")}
      </span>`
    : clarity ? "" : '<span class="ws-task-activity-empty">暂无进度动态</span>';
  return `<button type="button" class="ws-task-row ${taskHighlightClasses(task)}"
      data-dashboard-task="${Number(task.id)}" aria-label="查看任务 ${esc(task.title)} 的详情">
    <span class="ws-task-row-main">
      <span class="ws-task-row-top">
        ${clarity
          ? `<span class="ws-priority" title="${esc(task.priority || "中")}优先级" data-priority="${esc(task.priority || "中")}"></span>`
          : `<span class="prio prio-${task.priority === "高" ? "high" : task.priority === "低" ? "low" : "mid"}"><i class="dot"></i></span>`}
        <span class="ws-task-row-title"><strong>${esc(task.title)}</strong></span>
        ${clarity
          ? `<span class="ws-task-state">${esc(task.status)}</span><span class="ws-due">${esc(daysLeftText(task))}</span>`
          : badge(task.status, STATUS_CLASS[task.status] || "gray") + badge(daysLeftText(task), daysLeftClass(task))}
        ${!isFinishedTask(task) && task.dependency_warnings?.length ? badge("依赖提醒", "task-dependency") : ""}
      </span>
      <span class="ws-task-row-sub">${esc(responsibility)} · ${esc(taskProjectName(task) || "未归属造车组别")} · ${esc(people)}</span>
      ${clarity ? '<span class="ws-task-progress">' : ""}
      <span class="ws-task-progress-head">${clarity ? "" : "<span>任务进度</span>"}<strong>${percent}%</strong></span>
      <span class="progress" role="progressbar" aria-label="任务进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span class="progress-inner blue" style="display:block;width:${percent}%"></span></span>
      ${clarity ? "</span>" : ""}
      ${activity}
    </span>
  </button>`;
}

function renderWorkspaceDashboard() {
  if (!state.me) return;
  const active = state.tasks.filter((task) => !["已完成", "已取消"].includes(task.status));
  const mine = active.filter((task) => taskParticipants(task).includes(Number(state.me.id)));
  const dueSoon = active.filter((task) => Number.isInteger(task.days_left) && task.days_left >= 0 && task.days_left <= 7);
  const overdue = active.filter(isOverdue);
  const metrics = [
    ["我的待办", mine.length, "含负责人及参与任务", "mine"],
    ["进行中任务", active.filter((task) => task.status === "进行中").length, "团队实时数据", "ongoing"],
    ["7 天内到期", dueSoon.length, "请及时确认进度", "due7"],
    ["逾期任务", overdue.length, overdue.length ? "需要优先处理" : "当前无逾期", "overdue"],
  ];
  const stats = document.getElementById("dashboard-stats");
  if (stats && document.documentElement?.dataset?.workspaceLayout === "clarity") {
    // Polling keeps the selected overview link in the tab order.
    for (const [, value, , focus] of metrics) {
      const link = document.getElementById(`dashboard-${focus}`);
      const label = link.querySelector(".ws-label").textContent;
      link.querySelector(".ws-value").textContent = value;
      link.setAttribute("aria-label", `查看${label}，${value} 项`);
      if (focus === "overdue") link.classList.toggle("has-overdue", value > 0);
    }
  } else if (stats) {
    stats.innerHTML = metrics.map(([label, value, note, focus]) =>
      `<a class="ws-dashboard-stat" href="/tasks?type=vehicle&focus=${focus}" aria-label="查看${esc(label)}任务">
        <span class="ws-label">${esc(label)}</span><strong class="ws-value">${value}</strong><span class="ws-footnote">${esc(note)}</span></a>`).join("");
  }
  const ranked = rankDashboardTasks(active, state.me.id);
  const target = document.getElementById("dashboard-task-list");
  if (target) target.innerHTML = ranked.map(dashboardTaskRow).join("") || '<p class="empty">当前没有待处理任务</p>';
}
addDataListener(renderWorkspaceDashboard);

document.addEventListener("DOMContentLoaded", () => {
  const get = name => document.getElementById("quick-links-" + name);
  const panel = document.getElementById("quick-links");
  if (!panel) return;
  const content = get("content"), message = get("message"), retry = get("retry");
  const edit = get("edit"), dialog = get("dialog"), form = get("form"), input = get("input");
  const preview = get("preview"), toggle = get("toggle"), result = get("result");
  const endpoint = "/api/workspace/quick-links";
  let saved = null;

  async function request(url, options) {
    const response = await BusinessUI.fetch(url, options);
    const data = await response.json();
    if (!response.ok || !data.ok || typeof data.html !== "string") {
      throw new Error(data.error || "快捷链接加载失败，请重试。");
    }
    return data;
  }

  function display(data) {
    saved = data;
    // Only the server's escaped Markdown rendering goes into the document.
    content.innerHTML = data.html;
    panel.hidden = !edit && !data.html;
    message.hidden = Boolean(data.html);
    message.textContent = data.html ? "" : "点击“编辑”，为团队添加常用链接。";
    retry.hidden = true;
    if (edit) edit.disabled = typeof data.markdown !== "string";
  }

  async function load() {
    if (retry.disabled || dialog?.open) return;
    retry.disabled = true;
    if (edit) edit.disabled = true;
    try {
      display(await request(endpoint));
    } catch (error) {
      panel.hidden = message.hidden = retry.hidden = false;
      message.textContent = error.message;
    } finally {
      retry.disabled = false;
    }
  }
  retry.addEventListener("click", load);
  document.getElementById("refresh-now")?.addEventListener("click", load);
  load();
  if (!edit) return;

  function showPreview(active) {
    input.hidden = active;
    preview.hidden = !active;
    toggle.textContent = active ? "继续编辑" : "预览";
  }
  edit.addEventListener("click", () => {
    input.value = saved.markdown;
    result.textContent = "";
    showPreview(false);
    dialog.showModal();
    input.focus();
  });
  get("cancel").addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", event => { if (toggle.disabled) event.preventDefault(); });

  function submit(isPreview) {
    result.textContent = isPreview ? "正在生成预览…" : "正在保存…";
    BusinessUI.action("quick-links", form.elements, async () => {
      const data = await request(isPreview ? endpoint + "/preview" : endpoint, {
        method: isPreview ? "POST" : "PUT",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({markdown: input.value, version: saved.version}),
      });
      result.textContent = "";
      if (isPreview) {
        preview.innerHTML = data.html;
        if (!data.html) preview.textContent = "暂无内容，保存后将隐藏面板。";
        showPreview(true);
        preview.focus();
      } else {
        display(data);
        dialog.close();
      }
    }, error => { result.textContent = error; });
  }
  toggle.addEventListener("click", () => {
    if (preview.hidden) return submit(true);
    showPreview(false);
    input.focus();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    submit(false);
  });
});

document.addEventListener("DOMContentLoaded", () =>
  document.getElementById("dashboard-task-list")?.addEventListener("click", (event) => {
    const row = event.target.closest("[data-dashboard-task]");
    if (row) openTaskPreview(Number(row.dataset.dashboardTask));
  }),
);
