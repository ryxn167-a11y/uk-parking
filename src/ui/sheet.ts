import type { EvaluationResult, ParkingSpot } from '../types';
import { formatUkDayTime } from '../rules/timeParser';
import {
  buildGoogleMapsLinks,
  estimateWalk,
  type GoogleMapsLinks,
  type LatLon,
} from '../utils/navigation';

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
  'dft-dtro': 'DfT D-TRO Official',
};

function formatSourceLabel(source: string): string {
  if (SOURCE_LABELS[source]) return SOURCE_LABELS[source];
  if (source === 'bcp') return 'BCP Council + OSM';
  const pretty = source
    .replace(/-\d+$/, '')
    .replace(/-/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
  return `${pretty} Council + OSM`;
}

function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export interface DetailSheetContext {
  targetPoint?: LatLon | null;
  destination?: { lat: number; lon: number; label: string } | null;
}

export function renderDetailSheet(
  container: HTMLElement,
  spot: ParkingSpot,
  evaluation: EvaluationResult,
  callbacks: {
    onClose: () => void;
    onParkHere: (spot: ParkingSpot, evaluation: EvaluationResult, point: LatLon) => void;
    onCopyCode: (code: string) => void;
    onShareLocation: (links: GoogleMapsLinks) => void;
    onGoogleMapsOpened?: (mode: 'pin' | 'drive', spotName: string) => void;
  },
  context: DetailSheetContext = {}
): void {
  const targetPoint: LatLon = context.targetPoint ?? { lat: spot.lat, lon: spot.lon };
  const walk = context.destination ? estimateWalk(targetPoint, context.destination) : null;
  const mapsLinks = buildGoogleMapsLinks({
    lat: targetPoint.lat,
    lon: targetPoint.lon,
    name: spot.name,
    subtitle: spot.subtitle,
    statusBadge: evaluation.badge,
    destinationLabel: context.destination?.label,
    walkSummary: walk?.summary,
  });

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
        ${
          walk && context.destination
            ? `<div class="walk-to-dest-pill" id="walk-to-dest-pill">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" aria-hidden="true">
                  <circle cx="13" cy="4.5" r="1.8" />
                  <path d="M9.5 21 11.2 14l2.3 2.2V21M10.8 9.2l2.4-1.2 2.3 2.6 2.5.4M11.2 14l1-4.8-3 1.4-1 2.4" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
                <span>${escapeHtml(walk.summary)} to <strong>${escapeHtml(context.destination.label)}</strong></span>
              </div>`
            : ''
        }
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

    <div class="sheet-actions two-col">
      <a
        id="open-gmaps-pin-btn"
        class="btn-primary btn-with-icon"
        href="${mapsLinks.openPinUrl}"
        target="_blank"
        rel="noopener noreferrer"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
          <path d="M12 21s-6.5-5.4-6.5-11a6.5 6.5 0 1 1 13 0c0 5.6-6.5 11-6.5 11Z" stroke-linejoin="round" />
          <circle cx="12" cy="10" r="2.3" />
        </svg>
        <span>Open in Maps</span>
      </a>
      <a
        id="drive-gmaps-btn"
        class="btn-drive btn-with-icon"
        href="${mapsLinks.driveUrl}"
        target="_blank"
        rel="noopener noreferrer"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
          <path d="M12 3 4.5 20.5 12 16.5l7.5 4L12 3Z" stroke-linejoin="round" />
        </svg>
        <span>Drive Now</span>
      </a>
    </div>

    <div class="sheet-actions three-col sheet-actions-secondary">
      <button id="share-location-btn" class="btn-secondary btn-with-icon" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" aria-hidden="true">
          <circle cx="18" cy="5" r="2.5" />
          <circle cx="6" cy="12" r="2.5" />
          <circle cx="18" cy="19" r="2.5" />
          <path d="m8.3 13.3 7.4 4.4M15.7 6.3 8.3 10.7" stroke-linecap="round" />
        </svg>
        <span>Share</span>
      </button>
      <a
        id="street-view-btn"
        class="btn-secondary btn-with-icon"
        href="${mapsLinks.streetViewUrl}"
        target="_blank"
        rel="noopener noreferrer"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" aria-hidden="true">
          <circle cx="12" cy="7" r="3" />
          <path d="M5 19.5c0-3.2 3.1-5.5 7-5.5s7 2.3 7 5.5" stroke-linecap="round" />
          <path d="M2 12c0 3 2.1 5.6 5.1 6.6M22 12c0 3-2.1 5.6-5.1 6.6" stroke-linecap="round" opacity="0.55" />
        </svg>
        <span>Street View</span>
      </a>
      <button id="park-here-btn" class="btn-secondary btn-with-icon" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" aria-hidden="true">
          <circle cx="12" cy="13" r="7.5" />
          <path d="M12 9.5V13l2.3 1.4M9.5 2.5h5" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        <span>${evaluation.status === 'suspended' ? 'Timer' : 'Park Timer'}</span>
      </button>
    </div>

    <p class="auto-tip-note">Opens exact pin in Google Maps &amp; saves to Recents for Android Auto. Always check physical street signs.</p>
  `;

  container.querySelector('#detail-close-btn')?.addEventListener('click', callbacks.onClose);
  container.querySelector('#open-gmaps-pin-btn')?.addEventListener('click', () => {
    callbacks.onGoogleMapsOpened?.('pin', spot.name);
  });
  container.querySelector('#drive-gmaps-btn')?.addEventListener('click', () => {
    callbacks.onGoogleMapsOpened?.('drive', spot.name);
  });
  container.querySelector('#share-location-btn')?.addEventListener('click', () => {
    callbacks.onShareLocation(mapsLinks);
  });
  container.querySelector('#park-here-btn')?.addEventListener('click', () => {
    callbacks.onParkHere(spot, evaluation, targetPoint);
  });
  container.querySelectorAll<HTMLButtonElement>('.copy-code-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const code = btn.dataset.code;
      if (code) callbacks.onCopyCode(code);
    });
  });
}
