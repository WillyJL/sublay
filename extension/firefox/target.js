"use strict";
// The right-clicked element, for shared/content.js.
globalThis.sublayTarget = ({ target }) => browser.menus.getTargetElement(target);
