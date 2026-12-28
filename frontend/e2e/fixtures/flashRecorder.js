/**
 * Record the ~300ms tf-up / tf-down flash classes of a cell. Sampling the class
 * after the write can miss the window on a loaded machine; a MutationObserver
 * armed BEFORE the write cannot.
 */

/** @param {import('@playwright/test').Locator} cell */
export function armFlashRecorder(cell) {
  return cell.evaluate((el) => {
    const node = /** @type {any} */ (el);
    node.__flashObserver?.disconnect();
    node.__flashes = [];
    node.__flashObserver = new MutationObserver(() => {
      for (const c of ['tf-up', 'tf-down']) if (el.classList.contains(c)) node.__flashes.push(c);
    });
    node.__flashObserver.observe(el, { attributes: true, attributeFilter: ['class'] });
  });
}

/** @param {import('@playwright/test').Locator} cell @returns {Promise<string[]>} */
export function flashesOf(cell) {
  return cell.evaluate((el) => /** @type {any} */ (el).__flashes ?? []);
}
