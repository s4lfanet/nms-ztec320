import { describe, expect, it } from 'vitest';
import { mikrotikCommands, rangeBounds } from './syslog';

describe('syslog', () => {
  it('menghitung rentang', () => {
    expect(rangeBounds('1h', '', 10_000_000)).toEqual({ from: 6400 });
    expect(rangeBounds('date', '')).toEqual({});
    const d = rangeBounds('date', '2026-12-26');
    expect(d.to! - d.from!).toBe(86399);
  });
  it('tidak menyelipkan teks bebas ke perintah MikroTik', () => {
    expect(mikrotikCommands('1.2.3.4; /system reset', 5514)).toContain('remote=IP-SERVER-NMS remote-port=5514');
    expect(mikrotikCommands('10.0.0.2', 5514)).toContain('remote=10.0.0.2 ');
  });
});
