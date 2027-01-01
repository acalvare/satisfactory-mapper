import { useId, useMemo, useState, type MouseEvent } from 'react';

export interface SparklineMarker {
  index: number;
  label: string;
  color?: string;
}

export interface SparklineProps {
  values: number[];
  width?: number;
  height?: number;
  strokeColor?: string;
  fillArea?: boolean;
  markers?: SparklineMarker[];
  labels?: string[];
  unit?: string;
  showLastDot?: boolean;
  interactive?: boolean;
  responsive?: boolean;
  className?: string;
  ariaLabel?: string;
  minValue?: number;
  maxValue?: number;
}

function formatSparkValue(value: number, unit?: string): string {
  if (!Number.isFinite(value)) return '0';
  const abs = Math.abs(value);
  let numStr: string;
  if (abs >= 10_000) {
    numStr = `${(value / 1_000).toFixed(1)}k`;
  } else if (Math.abs(value - Math.round(value)) < 0.05) {
    numStr = Math.round(value).toLocaleString();
  } else {
    numStr = value.toFixed(1);
  }
  return unit ? `${numStr}${unit}` : numStr;
}

function buildSmoothPath(points: Array<{ x: number; y: number }>): string {
  if (points.length === 0) return '';
  if (points.length === 1) return `M ${points[0].x.toFixed(2)} ${points[0].y.toFixed(2)}`;
  if (points.length === 2) {
    return `M ${points[0].x.toFixed(2)} ${points[0].y.toFixed(2)} L ${points[1].x.toFixed(2)} ${points[1].y.toFixed(2)}`;
  }

  let d = `M ${points[0].x.toFixed(2)} ${points[0].y.toFixed(2)}`;
  for (let i = 0; i < points.length - 1; i++) {
    const p0 = points[Math.max(0, i - 1)];
    const p1 = points[i];
    const p2 = points[i + 1];
    const p3 = points[Math.min(points.length - 1, i + 2)];

    const cp1x = p1.x + (p2.x - p0.x) / 6;
    const cp1y = p1.y + (p2.y - p0.y) / 6;
    const cp2x = p2.x - (p3.x - p1.x) / 6;
    const cp2y = p2.y - (p3.y - p1.y) / 6;

    d += ` C ${cp1x.toFixed(2)} ${cp1y.toFixed(2)}, ${cp2x.toFixed(2)} ${cp2y.toFixed(2)}, ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`;
  }
  return d;
}

export function Sparkline({
  values,
  width = 120,
  height = 32,
  strokeColor = '#34d399',
  fillArea = true,
  markers,
  labels,
  unit = '',
  showLastDot = true,
  interactive,
  responsive = false,
  className = '',
  ariaLabel = 'Trend sparkline',
  minValue,
  maxValue,
}: SparklineProps) {
  const reactId = useId();
  const gradientId = useMemo(
    () => `spark-grad-${reactId.replace(/[^a-zA-Z0-9_-]/g, '')}`,
    [reactId],
  );
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);

  const safeW = Number.isFinite(width) && width > 4 ? width : 120;
  const safeH = Number.isFinite(height) && height > 4 ? height : 32;
  const isMini = safeH < 22 || safeW < 64;
  const isInteractive = interactive ?? !isMini;

  const cleanValues = useMemo(
    () =>
      (Array.isArray(values) ? values : []).map((v) =>
        typeof v === 'number' && Number.isFinite(v) ? v : 0,
      ),
    [values],
  );

  const markerMap = useMemo(() => {
    const map = new Map<number, SparklineMarker>();
    for (const m of markers ?? []) {
      if (Number.isInteger(m.index) && m.index >= 0 && m.index < cleanValues.length) {
        map.set(m.index, m);
      }
    }
    return map;
  }, [markers, cleanValues.length]);

  const geometry = useMemo(() => {
    const padX = isMini ? 2 : 4;
    const padTop = isMini ? 2 : 5;
    const padBottom = isMini ? 2 : 4;
    const plotW = Math.max(1, safeW - padX * 2);
    const plotH = Math.max(1, safeH - padTop - padBottom);

    if (cleanValues.length === 0) {
      return {
        points: [] as Array<{ x: number; y: number }>,
        linePath: '',
        areaPath: '',
        baselineY: padTop + plotH,
        zeroY: null as number | null,
      };
    }

    if (cleanValues.length === 1) {
      const pt = { x: padX + plotW / 2, y: padTop + plotH / 2 };
      return {
        points: [pt],
        linePath: '',
        areaPath: '',
        baselineY: padTop + plotH,
        zeroY: null as number | null,
      };
    }

    let minV = minValue !== undefined && Number.isFinite(minValue)
      ? minValue
      : Math.min(...cleanValues);
    let maxV = maxValue !== undefined && Number.isFinite(maxValue)
      ? maxValue
      : Math.max(...cleanValues);

    if (maxV < minV) {
      const tmp = minV;
      minV = maxV;
      maxV = tmp;
    }

    const span = maxV - minV;
    const isFlat = span < 1e-9;

    const points = cleanValues.map((v, idx) => {
      const x = padX + (idx / (cleanValues.length - 1)) * plotW;
      const normalized = isFlat ? 0.5 : (v - minV) / span;
      const clamped = Math.max(0, Math.min(1, normalized));
      const y = padTop + (1 - clamped) * plotH;
      return { x, y };
    });

    const linePath = buildSmoothPath(points);
    const baselineY = padTop + plotH;
    const first = points[0];
    const last = points[points.length - 1];
    const areaPath = `${linePath} L ${last.x.toFixed(2)} ${baselineY.toFixed(2)} L ${first.x.toFixed(2)} ${baselineY.toFixed(2)} Z`;

    const zeroY =
      !isFlat && minV < 0 && maxV > 0
        ? padTop + (1 - (0 - minV) / span) * plotH
        : null;

    return { points, linePath, areaPath, baselineY, zeroY };
  }, [cleanValues, safeW, safeH, isMini, minValue, maxValue]);

  const summaryTitle = useMemo(() => {
    if (cleanValues.length === 0) return `${ariaLabel}: no history data`;
    if (cleanValues.length === 1) {
      const lbl = labels?.[0] ? `${labels[0]}: ` : '';
      return `${lbl}${formatSparkValue(cleanValues[0], unit)}`;
    }
    const firstVal = cleanValues[0];
    const lastVal = cleanValues[cleanValues.length - 1];
    const diff = lastVal - firstVal;
    const sign = diff > 0 ? '+' : '';
    const markerCount = markerMap.size;
    const markerSuffix =
      markerCount > 0 ? ` (${markerCount} build ${markerCount === 1 ? 'edit' : 'edits'})` : '';
    return `${formatSparkValue(firstVal, unit)} -> ${formatSparkValue(lastVal, unit)} (${sign}${formatSparkValue(diff, unit)}) across ${cleanValues.length} saves${markerSuffix}`;
  }, [cleanValues, labels, unit, ariaLabel, markerMap.size]);

  const handleMouseMove = (e: MouseEvent<SVGSVGElement>) => {
    if (!isInteractive || geometry.points.length < 2) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const relX = ((e.clientX - rect.left) / rect.width) * safeW;
    let bestIdx = 0;
    let bestDist = Infinity;
    for (let i = 0; i < geometry.points.length; i++) {
      const dist = Math.abs(geometry.points[i].x - relX);
      if (dist < bestDist) {
        bestDist = dist;
        bestIdx = i;
      }
    }
    setHoverIndex(bestIdx);
  };

  const activeIndex =
    hoverIndex !== null && hoverIndex >= 0 && hoverIndex < geometry.points.length
      ? hoverIndex
      : null;
  const activePoint = activeIndex !== null ? geometry.points[activeIndex] : null;
  const activeValue = activeIndex !== null ? cleanValues[activeIndex] : null;
  const activeLabel = activeIndex !== null ? labels?.[activeIndex] : undefined;
  const activeMarker = activeIndex !== null ? markerMap.get(activeIndex) : undefined;

  const lastPoint =
    geometry.points.length > 0 ? geometry.points[geometry.points.length - 1] : null;

  const svgProps = responsive
    ? {
        viewBox: `0 0 ${safeW} ${safeH}`,
        preserveAspectRatio: 'none' as const,
        className: `block w-full select-none ${isInteractive ? 'cursor-crosshair' : ''} ${className}`,
        style: { height: `${safeH}px` },
      }
    : {
        width: safeW,
        height: safeH,
        viewBox: `0 0 ${safeW} ${safeH}`,
        className: `block shrink-0 select-none ${isInteractive ? 'cursor-crosshair' : ''} ${className}`,
      };

  const svgEl = (
    <svg
      {...svgProps}
      role="img"
      aria-label={ariaLabel}
      onMouseMove={isInteractive ? handleMouseMove : undefined}
      onMouseLeave={isInteractive ? () => setHoverIndex(null) : undefined}
    >
      <title>{summaryTitle}</title>
      <defs>
        <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={strokeColor} stopOpacity={isMini ? 0.28 : 0.26} />
          <stop offset="100%" stopColor={strokeColor} stopOpacity={0.02} />
        </linearGradient>
      </defs>

      {cleanValues.length === 0 ? (
        <line
          x1={2}
          y1={safeH / 2}
          x2={safeW - 2}
          y2={safeH / 2}
          stroke="#334155"
          strokeWidth={1}
          strokeDasharray="2 2"
        />
      ) : cleanValues.length === 1 && lastPoint ? (
        <>
          <line
            x1={2}
            y1={lastPoint.y}
            x2={safeW - 2}
            y2={lastPoint.y}
            stroke={strokeColor}
            strokeOpacity={0.3}
            strokeWidth={1}
            strokeDasharray="2 2"
          />
          <circle
            cx={lastPoint.x}
            cy={lastPoint.y}
            r={isMini ? 1.8 : 2.6}
            fill={strokeColor}
          />
        </>
      ) : (
        <>
          {/* Optional zero reference line for signed series (e.g. net balance) */}
          {geometry.zeroY !== null && (
            <line
              x1={isMini ? 1 : 3}
              y1={geometry.zeroY}
              x2={safeW - (isMini ? 1 : 3)}
              y2={geometry.zeroY}
              stroke="#475569"
              strokeOpacity={0.45}
              strokeWidth={0.8}
              strokeDasharray="2 2"
            />
          )}

          {/* Subtle gradient fill */}
          {fillArea && geometry.areaPath && (
            <path d={geometry.areaPath} fill={`url(#${gradientId})`} />
          )}

          {/* Vertical amber dashed edit markers */}
          {Array.from(markerMap.values()).map((m) => {
            const pt = geometry.points[m.index];
            if (!pt) return null;
            const mColor = m.color || '#f59e0b';
            return (
              <g key={`marker-${m.index}`}>
                <line
                  x1={pt.x}
                  y1={2}
                  x2={pt.x}
                  y2={safeH - 2}
                  stroke={mColor}
                  strokeOpacity={0.8}
                  strokeWidth={isMini ? 1 : 1.2}
                  strokeDasharray="2 2"
                />
                {!isMini && (
                  <circle
                    cx={pt.x}
                    cy={3.2}
                    r={2.1}
                    fill={mColor}
                    stroke="#0b111b"
                    strokeWidth={0.8}
                  >
                    <title>{m.label}</title>
                  </circle>
                )}
              </g>
            );
          })}

          {/* Smooth sparkline curve */}
          {geometry.linePath && (
            <path
              d={geometry.linePath}
              fill="none"
              stroke={strokeColor}
              strokeWidth={isMini ? 1.4 : 1.75}
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          )}

          {/* Last value dot */}
          {showLastDot && lastPoint && activeIndex === null && (
            <circle
              cx={lastPoint.x}
              cy={lastPoint.y}
              r={isMini ? 1.6 : 2.4}
              fill={strokeColor}
              stroke="#080c12"
              strokeWidth={isMini ? 0.5 : 1}
            />
          )}

          {/* Interactive hover scrub guide + dot */}
          {isInteractive && activePoint && (
            <g>
              <line
                x1={activePoint.x}
                y1={2}
                x2={activePoint.x}
                y2={safeH - 2}
                stroke="#94a3b8"
                strokeOpacity={0.45}
                strokeWidth={1}
              />
              <circle
                cx={activePoint.x}
                cy={activePoint.y}
                r={3.2}
                fill="#0b111b"
                stroke={activeMarker ? activeMarker.color || '#f59e0b' : strokeColor}
                strokeWidth={1.8}
              />
            </g>
          )}
        </>
      )}
    </svg>
  );

  if (!isInteractive) {
    return svgEl;
  }

  return (
    <div className={`relative ${responsive ? 'w-full' : 'inline-block'}`}>
      {svgEl}
      {activeIndex !== null && activeValue !== null && activePoint && (
        <div
          className="pointer-events-none absolute -top-1 z-20 whitespace-nowrap rounded border border-[#2a3b55] bg-[#0b1220]/95 px-2 py-1 font-mono text-[10px] text-slate-100 shadow-lg"
          style={{
            left: `${Math.max(8, Math.min(92, (activePoint.x / safeW) * 100))}%`,
            transform: 'translate(-50%, -100%)',
          }}
        >
          <div className="flex items-center gap-1.5">
            {activeLabel && <span className="text-slate-400">{activeLabel}</span>}
            <span className="cad-num font-semibold" style={{ color: strokeColor }}>
              {formatSparkValue(activeValue, unit)}
            </span>
          </div>
          {activeMarker && (
            <div className="mt-0.5 text-[9px] text-amber-300">
              Edit: {activeMarker.label}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
