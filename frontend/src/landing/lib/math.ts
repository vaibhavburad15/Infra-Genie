export const clamp = (x: number, min = 0, max = 1) => Math.min(max, Math.max(min, x));

/** Progress of p between a and b, as 0 to 1. */
export const span = (p: number, a: number, b: number) => clamp((p - a) / (b - a));

export const ease = (t: number) => t * t * (3 - 2 * t);
