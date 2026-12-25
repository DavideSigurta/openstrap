import { useEffect, useRef } from 'react';
import { echarts, type ECOption } from './echarts';

export interface EChartClickEvent {
  dataIndex?: number;
  name?: string;
  seriesName?: string;
  value?: unknown;
}

interface EChartProps {
  option: ECOption;
  height?: number;
  className?: string;
  onPointClick?: (event: EChartClickEvent) => void;
}

export function EChart({ option, height = 240, className = '', onPointClick }: EChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const instanceRef = useRef<echarts.ECharts | null>(null);
  const clickHandlerRef = useRef(onPointClick);
  clickHandlerRef.current = onPointClick;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = echarts.init(el, undefined, { renderer: 'canvas' });
    instanceRef.current = chart;

    const handleClick = (params: unknown) => {
      if (!clickHandlerRef.current || typeof params !== 'object' || params === null) return;
      const ev = params as EChartClickEvent;
      clickHandlerRef.current(ev);
    };
    chart.on('click', handleClick);

    const observer = new ResizeObserver(() => {
      if (!chart.isDisposed()) {
        chart.resize();
      }
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      chart.off('click', handleClick);
      chart.dispose();
      instanceRef.current = null;
    };
  }, []);

  useEffect(() => {
    const chart = instanceRef.current;
    if (!chart || chart.isDisposed()) return;
    chart.setOption(option, { notMerge: true, lazyUpdate: true });
  }, [option]);

  return (
    <div
      ref={containerRef}
      className={className}
      style={{ width: '100%', height: `${height}px` }}
    />
  );
}
