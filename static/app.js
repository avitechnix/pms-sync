function escapeHtml(value) {
  const element = document.createElement("div");
  element.textContent = value == null ? "" : String(value);
  return element.innerHTML;
}

async function fetchJson(url, options) {
  const response = await fetch(url, options);
  const body = await response.json();
  if (!response.ok) {
    throw new Error(body.error?.message || `Request failed (${response.status})`);
  }
  return body;
}

async function fetchList(url, collection) {
  const items = [];
  let next = url;
  while (next) {
    const page = await fetchJson(next);
    items.push(...page[collection]);
    next = page.nextPageToken
      ? `${url}?pageToken=${encodeURIComponent(page.nextPageToken)}`
      : null;
  }
  return items;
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
      `<strong>${escapeHtml(entry.eventType)}</strong>` +
      `<div class="timeline-description">${escapeHtml(
        entry.description || ""
      )}</div>` +
      `<div class="muted">${escapeHtml(
        formatTimestamp(entry.recordedAt, timezone)
      )} · Run ${escapeHtml(entry.run)}</div>`;
    container.appendChild(item);
  });
}

async function loadRuns() {
  const message = document.querySelector("#run-message");
  const runsTable = document.querySelector("#runs-table");
  const buttons = document.querySelector("#snapshot-buttons");
  try {
    const [runs, snapshots] = await Promise.all([
      fetchList("/v1/runs", "runs"),
      fetchList("/v1/snapshots", "snapshots"),
    ]);
    runsTable.innerHTML = runs
      .map(
        (run) =>
          `<tr>` +
          `<td>${escapeHtml(run.snapshot)}</td>` +
          `<td>${escapeHtml(run.generatedAt)}</td>` +
          `<td>${escapeHtml(run.ranAt)}</td>` +
          `<td>${run.unitsUpserted}</td>` +
          `<td>${run.residentsUpserted}</td>` +
          `<td>${run.moveIns}</td>` +
          `<td>${run.moveOuts}</td>` +
          `<td>${run.skipped}</td>` +
          `<td>${run.flagged}</td>` +
          `</tr>`
      )
      .join("");

    buttons.innerHTML = "";
    snapshots.forEach((snapshot) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = `Run ${snapshot.displayName}`;
      button.addEventListener("click", async () => {
        button.disabled = true;
        message.textContent = `Running ${snapshot.displayName}...`;
        try {
          await fetchJson("/v1/runs", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({snapshot: snapshot.name}),
          });
          message.textContent = `Completed ${snapshot.displayName}.`;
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
    const units = await fetchList("/v1/properties/-/units", "units");
    table.innerHTML = units
      .map(
        (unit) =>
          `<tr>` +
          `<td><a href="/units/${encodeURIComponent(unit.propertyId)}/` +
          `${encodeURIComponent(unit.remoteId)}">` +
          `${escapeHtml(unit.number)}</a></td>` +
          `<td>${escapeHtml(unit.building)}</td>` +
          `<td>${escapeHtml(unit.floorplan)}</td>` +
          `<td>${escapeHtml(unit.status)}</td>` +
          `<td>${escapeHtml(unit.rawStatus)}</td>` +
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
      `/v1/properties/${encodeURIComponent(propertyId)}/units/` +
        encodeURIComponent(unitId)
    );
    const timezone = response.property && response.property.timezone;
    document.querySelector("#unit-heading").textContent =
      `Unit ${response.number}`;
    document.querySelector("#unit-summary").innerHTML =
      `<div class="card">` +
      `<strong>${escapeHtml(response.status)}</strong>` +
      ` (raw Lakeside code: ${escapeHtml(response.rawStatus)})` +
      `<div>Building: ${escapeHtml(response.building)}</div>` +
      `<div>Floorplan: ${escapeHtml(response.floorplan)}</div>` +
      `</div>`;

    document.querySelector("#unit-leases").innerHTML =
      response.leases
        .map(
          (lease) =>
            `<article class="card">` +
            `<strong>Lease ${escapeHtml(lease.remoteId)} — ` +
            `${escapeHtml(lease.status)}</strong>` +
            `<div>${escapeHtml(lease.startDate || "No start date")} to ` +
            `${escapeHtml(lease.endDate || "No end date")}</div>` +
            `<div>${lease.residents
              .map((resident) => {
                const name =
                  `${resident.firstName} ${resident.lastName}`;
                const identity = resident.synchronized
                  ? `<a href="/residents/${encodeURIComponent(propertyId)}/` +
                    `${encodeURIComponent(unitId)}/` +
                    `${encodeURIComponent(resident.remoteId)}">` +
                    `${escapeHtml(name)}</a>`
                  : `<span>${escapeHtml(name)}</span>`;
                const reason = resident.synchronized
                  ? ""
                  : ` — ${escapeHtml(resident.synchronizationReason)}`;
                return (
                  `${identity} (${escapeHtml(resident.customerType)})` +
                  reason
                );
              })
              .join(", ")}</div>` +
            `</article>`
        )
        .join("") || "<p>No leases recorded.</p>";

    document.querySelector("#unit-moved-in").innerHTML =
      response.movedIn
        .map(
          (record) =>
            `<div class="card">` +
            `<a href="/residents/${encodeURIComponent(propertyId)}/` +
            `${encodeURIComponent(unitId)}/` +
            `${encodeURIComponent(record.resident.remoteId)}">` +
            `${escapeHtml(record.resident.firstName)} ` +
            `${escapeHtml(record.resident.lastName)}</a>` +
            ` — lease ${escapeHtml(record.leaseRemoteId)}</div>`
        )
        .join("") || "<p>Nobody is currently moved in.</p>";

    renderTimeline(
      document.querySelector("#unit-change-log"),
      response.changes,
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
      `/v1/properties/${encodeURIComponent(propertyId)}/units/` +
        encodeURIComponent(unitId) + "/residents/" + encodeURIComponent(residentId)
    );
    const resident = response;
    const timezone = response.property && response.property.timezone;
    document.querySelector("#resident-heading").textContent =
      `${resident.firstName} ${resident.lastName}`;
    document.querySelector("#resident-summary").innerHTML =
      `<div class="card">` +
      `<div><strong>Type:</strong> ${escapeHtml(resident.customerType)}</div>` +
      `<div><strong>Effective status:</strong> ` +
      `${escapeHtml(resident.effectiveStatus)}</div>` +
      `<div><strong>Move-in date:</strong> ` +
      `${escapeHtml(resident.moveInDate || "None")}</div>` +
      `<div><strong>Move-out date:</strong> ` +
      `${escapeHtml(resident.moveOutDate || "None")}</div>` +
      `<div><strong>Email:</strong> ${escapeHtml(resident.email || "None")}</div>` +
      `<div><strong>Phone:</strong> ${escapeHtml(resident.phone || "None")}</div>` +
      `<div><strong>Moved in now:</strong> ` +
      `${response.movedIn ? "Yes" : "No"}</div>` +
      `</div>`;

    const decisions = response.workflowDecisions;
    const reasons = [];
    if (!response.movedIn && decisions.moveIn) {
      reasons.push(
        `Move-in stopped: ${decisions.moveIn.reason || "No reason recorded"}`
      );
    }
    if (
      response.movedIn &&
      decisions.moveOut &&
      !decisions.moveOut.eligible
    ) {
      reasons.push(
        `Move-out stopped: ${decisions.moveOut.reason || "No reason recorded"}`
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
      response.changes,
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
    const url = `/v1/properties/${encodeURIComponent(page.dataset.propertyId)}`;
    const [property, changes] = await Promise.all([
      fetchJson(url),
      fetchList(`${url}/changes`, "changes"),
    ]);
    renderTimeline(
      document.querySelector("#property-change-log"),
      changes,
      property.timezone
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
