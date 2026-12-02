import '@testing-library/jest-dom/vitest';

// jsdom does not implement scrolling.
if (typeof Element !== 'undefined') Element.prototype.scrollTo = () => undefined;
