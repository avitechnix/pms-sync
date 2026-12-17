function escapeHtml(value) {
  const element = document.createElement("div");
  element.textContent = value == null ? "" : String(value);
  return element.innerHTML;
}

async function fetchJson(url, options) {
  const response = await fetch(url, options);
  const body = await response.json();
  if (!response.ok) {
    throw new Error(body.error || `Request failed (${response.status})`);
  }
  return body;
}

function formatTimestamp(value, timezone) {
  if (!value) {
    return "";
  }
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "long",
    timeZone: timezone || undefined,
  }).format(new Date(value));
}

function renderTimeline(container, entries, timezone) {
  container.innerHTML = "";
  if (!entries.length) {
    container.innerHTML = "<p>No changes recorded.</p>";
    return;
  }
  entries.forEach((entry) => {
    const item = document.createElement("article");
    item.className = "timeline-entry";
    item.innerHTML =
      `<strong>${escapeHtml(entry.event_type)}</strong>` +
      `<div class="timeline-description">${escapeHtml(
        entry.description || ""
      )}</div>` +
      `<div class="muted">${escapeHtml(
        formatTimestamp(entry.recorded_at, timezone)
      )} · Run ${escapeHtml(entry.run_id)}</div>`;
    container.appendChild(item);
  });
}

async function loadRuns() {
  const message = document.querySelector("#run-message");
  const runsTable = document.querySelector("#runs-table");
  const buttons = document.querySelector("#snapshot-buttons");
  try {
    const [runsResponse, snapshotsResponse] = await Promise.all([
      fetchJson("/api/runs"),
      fetchJson("/api/snapshots"),
    ]);
    runsTable.innerHTML = runsResponse.runs
      .map(
        (run) =>
          `<tr>` +
          `<td>${escapeHtml(run.source)}</td>` +
          `<td>${escapeHtml(run.generated_at)}</td>` +
          `<td>${escapeHtml(run.ran_at)}</td>` +
          `<td>${run.units_upserted}</td>` +
          `<td>${run.residents_upserted}</td>` +
          `<td>${run.move_ins}</td>` +
          `<td>${run.move_outs}</td>` +
          `<td>${run.skipped}</td>` +
          `<td>${run.flagged}</td>` +
          `</tr>`
      )
      .join("");

    buttons.innerHTML = "";
    snapshotsResponse.snapshots.forEach((snapshot) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = `Run ${snapshot.name}`;
      button.addEventListener("click", async () => {
        button.disabled = true;
        message.textContent = `Running ${snapshot.name}...`;
        try {
          await fetchJson("/api/runs", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({data_file: snapshot.path}),
          });
          message.textContent = `Completed ${snapshot.name}.`;
          await loadRuns();
        } catch (error) {
          message.textContent = error.message;
        } finally {
          button.disabled = false;
        }
      });
      buttons.appendChild(button);
    });
  } catch (error) {
    message.textContent = error.message;
  }
}

async function loadUnits() {
  const message = document.querySelector("#unit-message");
  const table = document.querySelector("#units-table");
  try {
    const response = await fetchJson("/api/units");
    table.innerHTML = response.units
      .map(
        (unit) =>
          `<tr>` +
          `<td><a href="/units/${encodeURIComponent(unit.property_id)}/` +
          `${encodeURIComponent(unit.remote_id)}">` +
          `${escapeHtml(unit.number)}</a></td>` +
          `<td>${escapeHtml(unit.building)}</td>` +
          `<td>${escapeHtml(unit.floorplan)}</td>` +
          `<td>${escapeHtml(unit.status)}</td>` +
          `<td>${escapeHtml(unit.raw_status)}</td>` +
          `</tr>`
      )
      .join("");
  } catch (error) {
    message.textContent = error.message;
  }
}

async function loadUnit() {
  const detail = document.querySelector("#unit-detail");
  const message = document.querySelector("#unit-message");
  const propertyId = detail.dataset.propertyId;
  const unitId = detail.dataset.unitId;
  try {
    const response = await fetchJson(
      `/api/units/${encodeURIComponent(propertyId)}/` +
        encodeURIComponent(unitId)
    );
    const timezone = response.property && response.property.timezone;
    document.querySelector("#unit-heading").textContent =
      `Unit ${response.unit.number}`;
    document.querySelector("#unit-summary").innerHTML =
      `<div class="card">` +
      `<strong>${escapeHtml(response.unit.status)}</strong>` +
      ` (raw Lakeside code: ${escapeHtml(response.unit.raw_status)})` +
      `<div>Building: ${escapeHtml(response.unit.building)}</div>` +
      `<div>Floorplan: ${escapeHtml(response.unit.floorplan)}</div>` +
      `</div>`;

    document.querySelector("#unit-leases").innerHTML =
      response.leases
        .map(
          (lease) =>
            `<article class="card">` +
            `<strong>Lease ${escapeHtml(lease.remote_id)} — ` +
            `${escapeHtml(lease.status)}</strong>` +
            `<div>${escapeHtml(lease.start_date || "No start date")} to ` +
            `${escapeHtml(lease.end_date || "No end date")}</div>` +
            `<div>${lease.residents
              .map((resident) => {
                const name =
                  `${resident.first_name} ${resident.last_name}`;
                const identity = resident.synchronized
                  ? `<a href="/residents/${encodeURIComponent(propertyId)}/` +
                    `${encodeURIComponent(unitId)}/` +
                    `${encodeURIComponent(resident.remote_id)}">` +
                    `${escapeHtml(name)}</a>`
                  : `<span>${escapeHtml(name)}</span>`;
                const reason = resident.synchronized
                  ? ""
                  : ` — ${escapeHtml(resident.synchronization_reason)}`;
                return (
                  `${identity} (${escapeHtml(resident.customer_type)})` +
                  reason
                );
              })
              .join(", ")}</div>` +
            `</article>`
        )
        .join("") || "<p>No leases recorded.</p>";

    document.querySelector("#unit-moved-in").innerHTML =
      response.moved_in
        .map(
          (record) =>
            `<div class="card">` +
            `<a href="/residents/${encodeURIComponent(propertyId)}/` +
            `${encodeURIComponent(unitId)}/` +
            `${encodeURIComponent(record.resident.remote_id)}">` +
            `${escapeHtml(record.resident.first_name)} ` +
            `${escapeHtml(record.resident.last_name)}</a>` +
            ` — lease ${escapeHtml(record.lease_remote_id)}</div>`
        )
        .join("") || "<p>Nobody is currently moved in.</p>";

    renderTimeline(
      document.querySelector("#unit-change-log"),
      response.change_log,
      timezone
    );
  } catch (error) {
    message.textContent = error.message;
  }
}

async function loadResident() {
  const detail = document.querySelector("#resident-detail");
  const message = document.querySelector("#resident-message");
  const propertyId = detail.dataset.propertyId;
  const unitId = detail.dataset.unitId;
  const residentId = detail.dataset.residentId;
  try {
    const response = await fetchJson(
      `/api/residents/${encodeURIComponent(propertyId)}/` +
        encodeURIComponent(unitId) + "/" + encodeURIComponent(residentId)
    );
    const resident = response.resident;
    const timezone = response.property && response.property.timezone;
    document.querySelector("#resident-heading").textContent =
      `${resident.first_name} ${resident.last_name}`;
    document.querySelector("#resident-summary").innerHTML =
      `<div class="card">` +
      `<div><strong>Type:</strong> ${escapeHtml(resident.customer_type)}</div>` +
      `<div><strong>Effective status:</strong> ` +
      `${escapeHtml(resident.effective_status)}</div>` +
      `<div><strong>Move-in date:</strong> ` +
      `${escapeHtml(resident.move_in_date || "None")}</div>` +
      `<div><strong>Move-out date:</strong> ` +
      `${escapeHtml(resident.move_out_date || "None")}</div>` +
      `<div><strong>Email:</strong> ${escapeHtml(resident.email || "None")}</div>` +
      `<div><strong>Phone:</strong> ${escapeHtml(resident.phone || "None")}</div>` +
      `<div><strong>Moved in now:</strong> ` +
      `${response.moved_in ? "Yes" : "No"}</div>` +
      `</div>`;

    const decisions = response.workflow_decisions;
    const reasons = [];
    if (!response.moved_in && decisions.move_in) {
      reasons.push(
        `Move-in stopped: ${decisions.move_in.reason || "No reason recorded"}`
      );
    }
    if (
      response.moved_in &&
      decisions.move_out &&
      !decisions.move_out.eligible
    ) {
      reasons.push(
        `Move-out stopped: ${decisions.move_out.reason || "No reason recorded"}`
      );
    }
    document.querySelector("#resident-workflow").innerHTML =
      `<div class="card"><strong>Workflow decision</strong>` +
      (reasons.length
        ? reasons.map((reason) => `<div>${escapeHtml(reason)}</div>`).join("")
        : "<div>No rejection reason recorded.</div>") +
      `</div>`;

    renderTimeline(
      document.querySelector("#resident-change-log"),
      response.change_log,
      timezone
    );
  } catch (error) {
    message.textContent = error.message;
  }
}

async function loadChangeLog() {
  const page = document.querySelector("#change-log");
  const message = document.querySelector("#change-log-message");
  try {
    const response = await fetchJson(
      `/api/change-log/${encodeURIComponent(page.dataset.propertyId)}`
    );
    renderTimeline(
      document.querySelector("#property-change-log"),
      response.change_log,
      response.property.timezone
    );
  } catch (error) {
    message.textContent = error.message;
  }
}

window.addEventListener("DOMContentLoaded", () => {
  const page = window.PMS_PAGE;
  if (page === "runs") {
    loadRuns();
  } else if (page === "units") {
    loadUnits();
  } else if (page === "unit") {
    loadUnit();
  } else if (page === "resident") {
    loadResident();
  } else if (page === "change-log") {
    loadChangeLog();
  }
});
