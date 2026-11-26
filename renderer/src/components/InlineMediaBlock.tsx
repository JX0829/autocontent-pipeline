import React from 'react';
import { Img, interpolate, staticFile, useCurrentFrame } from 'remotion';

/**
 * 片中插图（SPEC-20261120-inline-images · R4/R5/R7）
 *
 * 竖版与横版**共用这一个组件**，差异只有两条：
 *   · 竖版：height auto + objectFit contain + maxHeight 720（官网横版图两侧不裁，上下留白用背景色）
 *   · 横版：maxHeight 340（不与下方字幕区打架）
 * 没有 url 时返回 null —— 绝不允许出现「图裂/黑块/空白框」。
 */
export interface InlineMediaBlockProps {
  url?: string | null;
  source?: string | null;
  variant?: 'portrait' | 'landscape';
  maxHeight?: number;
}

const FONT = "'PingFang SC','Hiragino Sans GB','Helvetica Neue',sans-serif";

export const InlineMediaBlock: React.FC<InlineMediaBlockProps> = ({
  url,
  source,
  variant = 'portrait',
  maxHeight,
}) => {
  const frame = useCurrentFrame();
  if (!url) return null;

  const portrait = variant === 'portrait';
  const cap = maxHeight ?? (portrait ? 720 : 340);
  const opacity = interpolate(frame, [0, 10], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });

  return (
    <div style={{ width: '100%', display: 'flex', justifyContent: 'center', opacity }}>
      {/* 徽标要贴**图片**右下角，所以这里必须收缩包裹，不能撑满整行 */}
      <div
        style={{
          position: 'relative',
          display: 'inline-block',
          maxWidth: '100%',
          borderRadius: 20,
          overflow: 'hidden',
          background: 'rgba(8, 14, 22, 0.55)',
          border: '1px solid rgba(148, 163, 184, 0.18)',
          lineHeight: 0,
        }}
      >
        <Img
          src={staticFile(url)}
          style={{
            width: '100%',
            height: 'auto',
            maxHeight: cap,
            objectFit: 'contain',
            display: 'block',
          }}
        />
        {source ? (
          <div
            style={{
              position: 'absolute',
              right: 24,
              bottom: 16,
              fontFamily: FONT,
              fontSize: portrait ? 20 : 18,
              lineHeight: 1.2,
              color: '#FFFFFF',
              opacity: 0.75,
              padding: '6px 14px',
              borderRadius: 10,
              background: 'rgba(3, 6, 10, 0.55)',
              letterSpacing: 0.5,
            }}
          >
            来源：{source}
          </div>
        ) : null}
      </div>
    </div>
  );
};
