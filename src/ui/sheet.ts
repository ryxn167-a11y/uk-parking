import type { EvaluationResult, ParkingSpot } from '../types';
import { formatUkDayTime } from '../rules/timeParser';

const SOURCE_LABELS: Record<string, string> = {
  camden: 'Camden Official',
  richmond: 'Richmond Council + OSM',
  ealing: 'Ealing Council + OSM',
  hounslow: 'Hounslow Council + OSM',
  'hammersmith-fulham': 'H&F Council + OSM',
  rbkc: 'Kensington & Chelsea + OSM',
  kingston: 'Kingston Council + OSM',
  merton: 'Merton Council + OSM',
  lambeth: 'Lambeth Council + OSM',
  barnet: 'Barnet CPZ + OSM',
  haringey: 'Haringey CPZ + OSM',
  harrow: 'Harrow CPZ + OSM',
  newham: 'Newham Council + OSM',
  'barking-dagenham': 'Barking & Dagenham + OSM',
  'tower-hamlets': 'Tower Hamlets + OSM',
  islington: 'Islington CPZ + OSM',
  'city-of-london': 'City of London + OSM',
  westminster: 'Westminster + OSM',
  bexley: 'Bexley Council + OSM',
  brent: 'Brent Council + OSM',
  bromley: 'Bromley Council + OSM',
  croydon: 'Croydon Council + OSM',
  enfield: 'Enfield Council + OSM',
  greenwich: 'Greenwich Council + OSM',
  hackney: 'Hackney Council + OSM',
  havering: 'Havering Council + OSM',
  hillingdon: 'Hillingdon Council + OSM',
  lewisham: 'Lewisham Council + OSM',
  redbridge: 'Redbridge Council + OSM',
  southwark: 'Southwark Council + OSM',
  sutton: 'Sutton Council + OSM',
  'waltham-forest': 'Waltham Forest + OSM',
  wandsworth: 'Wandsworth Council + OSM',
  tfl: 'TfL Official',
  osm: 'OpenStreetMap',
};

function formatSourceLabel(source: string): string {
  return SOURCE_LABELS[source] || source.replace(/-/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function renderDetailSheet(
  container: HTMLElement,
  spot: ParkingSpot,
  evaluation: EvaluationResult,
  callbacks: {
    onClose: () => void;
    onParkHere: (spot: ParkingSpot, evaluation: EvaluationResult) => void;
    onCopyCode: (code: string) => void;
  }
): void {
  const directionsUrl = `https://www.google.com/maps/dir/?api=1&destination=${spot.lat},${spot.lon}`;
  const tagClass = `tag-${evaluation.status}`;
  const sourceBadge = formatSourceLabel(spot.source);

  const specs: Array<{ label: string; value: string; copyable?: string }> = [];
  if (spot.timesOfOperation) {
    specs.push({ label: 'Controlled Hours', value: spot.timesOfOperation });
  }
  if (spot.maximumStay) {
    specs.push({ label: 'Max Stay', value: spot.maximumStay });
  }
  if (spot.spaces) {
    specs.push({ label: 'Spaces', value: `${spot.spaces} ${spot.spaces === 1 ? 'bay' : 'spaces'}` });
  }
  if (spot.cpz) {
    specs.push({ label: 'CPZ Zone', value: spot.cpz });
  }
  if (spot.cashlessCode) {
    specs.push({ label: 'Pay-by-Phone Code', value: spot.cashlessCode, copyable: spot.cashlessCode });
  }
  if (spot.postcode) {
    specs.push({ label: 'Postcode', value: spot.postcode });
  }

  container.innerHTML = `
    <div class="sheet-top">
      <div>
        <div class="tag-row">
          <span class="status-tag ${tagClass}">${escapeHtml(evaluation.badge)}</span>
          <span class="source-pill">${escapeHtml(sourceBadge)}</span>
        </div>
        <h2 class="sheet-title">${escapeHtml(spot.name)}</h2>
        <p class="sheet-type">${escapeHtml(spot.subtitle)}</p>
      </div>
      <button class="sheet-close" id="detail-close-btn" type="button" aria-label="Close details">✕</button>
    </div>

    <div class="verdict-banner verdict-${evaluation.status}">
      <strong>${escapeHtml(evaluation.headline)}</strong>
      <p>${escapeHtml(evaluation.detail)}</p>
      ${
        evaluation.freeUntil && evaluation.status === 'free'
          ? `<div class="verdict-chip">Free until ${escapeHtml(formatUkDayTime(evaluation.freeUntil))}</div>`
          : ''
      }
    </div>

    ${
      specs.length > 0
        ? `<dl class="spec-grid">
            ${specs
              .map(
                (s) => `
              <div class="spec-item">
                <dt>${escapeHtml(s.label)}</dt>
                <dd>
                  <span>${escapeHtml(s.value)}</span>
                  ${
                    s.copyable
                      ? `<button class="copy-code-btn" data-code="${escapeHtml(s.copyable)}" type="button">Copy</button>`
                      : ''
                  }
                </dd>
              </div>`
              )
              .join('')}
          </dl>`
        : ''
    }

    ${
      spot.tariff
        ? `<div class="tariff-box">
            <span class="tariff-label">Tariff Information</span>
            <p>${escapeHtml(spot.tariff)}</p>
          </div>`
        : ''
    }

    <p class="disclaimer-note">Public open data — always verify the physical street signplate before leaving your vehicle.</p>

    <div class="sheet-actions two-col">
      <button id="park-here-btn" class="btn-primary" type="button">
        ${evaluation.status === 'suspended' ? 'Set Timer Anyway' : 'Park Here & Timer'}
      </button>
      <a class="btn-secondary" href="${directionsUrl}" target="_blank" rel="noopener noreferrer">
        Directions
      </a>
    </div>
  `;

  container.querySelector('#detail-close-btn')?.addEventListener('click', callbacks.onClose);
  container.querySelector('#park-here-btn')?.addEventListener('click', () => {
    callbacks.onParkHere(spot, evaluation);
  });
  container.querySelectorAll<HTMLButtonElement>('.copy-code-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const code = btn.dataset.code;
      if (code) callbacks.onCopyCode(code);
    });
  });
}
