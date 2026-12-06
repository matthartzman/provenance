/* Spike: does Word (WordApi 1.7) show critique annotations, with a card, suggestions and events? */
const log = (m) => { document.getElementById("log").textContent += m + "\n"; };
const SCHEMES = ["Red", "Green", "Blue", "Lavender", "Berry"];

Office.onReady((info) => {
  log(`Host: ${info.host}  Platform: ${info.platform}`);
  for (const v of ["1.3", "1.5", "1.6", "1.7", "1.8", "1.9"]) {
    log(`WordApi ${v}: ${Office.context.requirements.isSetSupported("WordApi", v)}`);
  }
  log(`WordApiDesktop 1.1: ${Office.context.requirements.isSetSupported("WordApiDesktop", "1.1")}`);
  log(`TaskPaneApi 1.1: ${Office.context.requirements.isSetSupported("TaskPaneApi", "1.1")}  width now ${window.innerWidth}px`);
  let last = window.innerWidth, timer;
  window.addEventListener("resize", () => { clearTimeout(timer); timer = setTimeout(() => {
    const w = window.innerWidth;
    if (w >= 300) { last = w; return; }
    log(`Pane shrank to ${w}px; asking Word for ${last}px`);
    try { Office.extensionLifeCycle.taskpane.setWidth(last); } catch (e) { log("setWidth failed: " + (e.message || e)); }
    setTimeout(() => log(`Width after asking: ${window.innerWidth}px`), 500);
  }, 300); });
  document.getElementById("underline").onclick = underline;
  document.getElementById("events").onclick = listen;
  document.getElementById("remove").onclick = removeAll;
});

async function underline() {
  try {
    await Word.run(async (ctx) => {
      const paras = ctx.document.body.paragraphs;
      paras.load("items/text");
      await ctx.sync();
      const n = Math.min(SCHEMES.length, paras.items.length);
      for (let i = 0; i < n; i++) {
        const p = paras.items[i];
        const title = ["Card.Strong", "Card.Mild", "Card.Weak", "Card.Strong", "Card.Mild"][i];
        p.insertAnnotations({
          critiques: [{
            colorScheme: SCHEMES[i],
            start: 0,
            length: p.text.length,
            popupOptions: {
              brandingTextResourceId: "Card.Brand",
              subtitleResourceId: "Card.Subtitle",
              titleResourceId: title,
              suggestions: [
                "Option one: a short replacement sentence.",
                "Option two: a much longer replacement that runs on for a while so we can see how much text the card is willing to show before it cuts the line or wraps it onto several lines of the popup.",
                "Option three.",
                "Option four (does a fourth show?)",
              ],
            },
          }],
        });
        log(`Underlined paragraph ${i + 1} in ${SCHEMES[i]}`);
      }
      await ctx.sync();
    });
  } catch (e) { log("ERROR underline: " + (e.message || e)); }
}

async function listen() {
  try {
    await Word.run(async (ctx) => {
      ctx.document.onAnnotationClicked.add(async (a) => { log("CLICKED " + JSON.stringify(a)); });
      ctx.document.onAnnotationHovered.add(async (a) => { log("HOVERED " + JSON.stringify(a)); });
      ctx.document.onAnnotationPopupAction.add(async (a) => { log("POPUP ACTION " + JSON.stringify(a)); });
      await ctx.sync();
      log("Listening. Click an underline, then accept a suggestion.");
    });
  } catch (e) { log("ERROR listen: " + (e.message || e)); }
}

async function removeAll() {
  try {
    await Word.run(async (ctx) => {
      const anns = ctx.document.body.getAnnotations();
      anns.load("items/id");
      await ctx.sync();
      anns.items.forEach((a) => a.delete());
      await ctx.sync();
      log(`Removed ${anns.items.length} annotation(s).`);
    });
  } catch (e) { log("ERROR remove: " + (e.message || e)); }
}
