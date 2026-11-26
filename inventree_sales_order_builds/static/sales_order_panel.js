/**
 * Auto Builds panel on a sales order (inventree-sales-order-builds).
 *
 * Shows what the plugin did for each assembly part on the order the last time it
 * ran - with the FULL reason for anything skipped (notifications are cut to fit
 * InvenTree's 250 characters) - the build orders linked to the order, and a
 * "Run again" button.
 *
 * Plain JavaScript, no build step: InvenTree loads this file and calls
 * renderPanel(target, data). data.api is InvenTree's own axios instance (session
 * login and CSRF already set up).
 */

const STATUS = {
    created: {label: 'Build created', colour: '#2f9e44'},
    covered: {label: 'Nothing to build', colour: '#868e96'},
    skipped: {label: 'Skipped', colour: '#e03131'},
};

function esc(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function badge(text, colour) {
    return `<span style="display:inline-block;padding:1px 8px;border-radius:10px;font-size:0.8em;`
        + `font-weight:600;color:#fff;background:${colour};white-space:nowrap">${esc(text)}</span>`;
}

function when(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    return isNaN(d) ? iso : d.toLocaleString();
}

function trigger(run) {
    const t = run.trigger || '';
    if (t === 'manual') return run.user ? `Run again by ${run.user}` : 'Run again';
    if (t === 'salesorder.issued') return 'Order issued';
    if (t.startsWith('order_salesorderlineitem')) return 'Order line changed';
    return t || 'Unknown';
}

function link(path, text) {
    // a link the SPA follows without reloading the page
    return `<a href="/web${esc(path)}" data-nav="${esc(path)}">${esc(text)}</a>`;
}

const TABLE = 'width:100%;border-collapse:collapse;font-size:0.9em';
const TH = 'text-align:left;padding:6px 8px;border-bottom:2px solid #ced4da;white-space:nowrap';
const TD = 'padding:6px 8px;border-bottom:1px solid #dee2e6;vertical-align:top';

function linesTable(data, run) {
    const lines = run.lines || [];
    if (!lines.length) {
        return '<p>No assembly parts on this order.</p>';
    }

    const rows = lines.map((line) => {
        const s = STATUS[line.status] || {label: line.status, colour: '#868e96'};
        let detail = '';
        if (line.status === 'created' && line.build) {
            detail = `Created ${link(`/manufacturing/build-order/${line.build}/`, line.build_reference || `#${line.build}`)} for ${esc(line.to_build)}`;
        } else if (line.status === 'skipped') {
            detail = `<div style="white-space:pre-wrap;word-break:break-word;color:#c92a2a">${esc(line.reason)}</div>`
                + `<div style="color:#868e96;font-size:0.85em;margin-top:2px">Would build ${esc(line.to_build)}</div>`;
        } else {
            detail = '<span style="color:#868e96">Already covered by stock or existing builds</span>';
        }
        return `<tr>
            <td style="${TD}">${link(`/part/${line.part}/`, line.part_name)}</td>
            <td style="${TD}">${badge(s.label, s.colour)}</td>
            <td style="${TD};text-align:right">${esc(line.ordered)}</td>
            <td style="${TD};text-align:right">${esc(line.from_stock)}</td>
            <td style="${TD};text-align:right">${esc(line.existing_builds)}</td>
            <td style="${TD}">${detail}</td>
        </tr>`;
    }).join('');

    return `<table style="${TABLE}">
        <thead><tr>
            <th style="${TH}">Part</th>
            <th style="${TH}">Result</th>
            <th style="${TH};text-align:right" title="Total ordered on this sales order">Ordered</th>
            <th style="${TH};text-align:right" title="Allocated or shipped from existing stock">From stock</th>
            <th style="${TH};text-align:right" title="Build orders already raised for this order">In builds</th>
            <th style="${TH}">Details</th>
        </tr></thead>
        <tbody>${rows}</tbody>
    </table>`;
}

function buildsTable(data, builds) {
    if (!builds.length) {
        return '<p style="color:#868e96">No build orders are linked to this sales order yet.</p>';
    }
    const rows = builds.map((b) => `<tr>
        <td style="${TD}">${link(`/manufacturing/build-order/${b.pk}/`, b.reference)}</td>
        <td style="${TD}">${link(`/part/${b.part}/`, b.part_name)}</td>
        <td style="${TD};text-align:right">${esc(b.completed)} / ${esc(b.quantity)}</td>
        <td style="${TD}">${esc(b.status_text)}</td>
    </tr>`).join('');
    return `<table style="${TABLE}">
        <thead><tr>
            <th style="${TH}">Build order</th>
            <th style="${TH}">Part</th>
            <th style="${TH};text-align:right">Built</th>
            <th style="${TH}">Status</th>
        </tr></thead>
        <tbody>${rows}</tbody>
    </table>`;
}

function render(target, data, state, message) {
    const run = state.last_run;
    const skipped = run ? (run.lines || []).filter((l) => l.status === 'skipped').length : 0;

    let summary;
    if (!run) {
        summary = '<p>The plugin hasn\'t run for this order yet. It runs when the order is issued.</p>';
    } else {
        summary = `<p style="margin:0 0 8px 0">
            <strong>Last run:</strong> ${esc(when(run.run_at))} &middot; ${esc(trigger(run))}
            &middot; ${esc(run.created)} created &middot; ${esc(skipped)} skipped
            &middot; mode: ${esc(run.mode)}
        </p>`;
        if (skipped) {
            summary += `<p style="margin:0 0 8px 0;color:#c92a2a">Fix the reasons below, then press
                <em>Run again</em>. Only the missing quantity is built - nothing is duplicated.</p>`;
        }
    }

    const button = `<button type="button" data-run
        ${state.can_run ? '' : 'disabled'}
        title="${esc(state.can_run ? 'Create any build orders this order still needs' : state.run_hint || 'You need permission to add build orders')}"
        style="padding:6px 14px;border-radius:4px;border:1px solid #228be6;
               background:${state.can_run ? '#228be6' : '#adb5bd'};color:#fff;
               cursor:${state.can_run ? 'pointer' : 'not-allowed'};font-weight:600">
        Run again
    </button>`;

    target.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:8px">
            <div>${summary}</div>
            <div>${button}</div>
        </div>
        ${message ? `<p data-message style="padding:8px;border-radius:4px;background:${message.error ? '#fff5f5' : '#ebfbee'};color:${message.error ? '#c92a2a' : '#2b8a3e'}">${esc(message.text)}</p>` : ''}
        ${state.run_hint && !state.order.in_progress ? `<p style="color:#868e96">${esc(state.run_hint)}</p>` : ''}
        ${run ? linesTable(data, run) : ''}
        <h5 style="margin:16px 0 6px 0">Build orders for this sales order</h5>
        ${buildsTable(data, state.builds || [])}
    `;

    target.querySelectorAll('a[data-nav]').forEach((a) => {
        a.addEventListener('click', (event) => {
            if (data.navigate && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
                event.preventDefault();
                data.navigate(a.getAttribute('data-nav'));
            }
        });
    });

    const runButton = target.querySelector('button[data-run]');
    if (runButton && state.can_run) {
        runButton.addEventListener('click', () => rerun(target, data, runButton));
    }
}

function errorText(error) {
    return error?.response?.data?.detail || error?.message || 'Something went wrong.';
}

function baseUrl(data) {
    return (data.context?.base_url || '/plugin/salesorderbuilds/').replace(/\/?$/, '/');
}

async function rerun(target, data, button) {
    button.disabled = true;
    button.textContent = 'Running…';
    try {
        const response = await data.api.post(`${baseUrl(data)}order/${data.id}/run/`, {});
        const run = response.data.last_run || {};
        const skipped = (run.lines || []).filter((l) => l.status === 'skipped').length;
        const text = `Done: ${run.created || 0} build order(s) created, ${skipped} skipped.`;
        render(target, data, response.data, {text, error: false});
    } catch (error) {
        const state = error?.response?.data;
        if (state && state.order) {
            render(target, data, state, {text: errorText(error), error: true});
        } else {
            button.disabled = false;
            button.textContent = 'Run again';
            const p = document.createElement('p');
            p.style.color = '#c92a2a';
            p.textContent = errorText(error);
            target.prepend(p);
        }
    }
}

export async function renderPanel(target, data) {
    if (!target) {
        console.error('Auto Builds panel: no target to render into');
        return;
    }
    target.innerHTML = '<p>Loading…</p>';
    try {
        const response = await data.api.get(`${baseUrl(data)}order/${data.id}/`);
        render(target, data, response.data, null);
    } catch (error) {
        target.innerHTML = `<p style="color:#c92a2a">Couldn't load the Auto Builds results: ${esc(errorText(error))}</p>`;
    }
}
