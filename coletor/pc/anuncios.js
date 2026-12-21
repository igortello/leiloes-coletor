// Coleta pelo computador do usuário (21/12/2026). Roda no navegador embutido do app Claude, numa aba do site
// venda-imoveis.caixa.gov.br. Uso: cole este arquivo + "\nanuncios([\"<número>\", ...])" (até 15 por chamada).
// Abre o anúncio público de cada imóvel, um de cada vez com pausa de 1,5 s, e devolve só as linhas que o coletor usa
// (financiamento, datas e valores das praças, edital, matrícula, débitos, ocupação) e os links de documentos.
async function anuncios(nums) {
  const pausa = ms => new Promise(r => setTimeout(r, ms));
  const util = /Permite (financiamento|utiliza)|Data d[oa]s?|Valor m[íi]nimo de venda|Edital:|N[úu]mero do item:|Leiloeiro|Matr[íi]cula\(s\):|Of[íi]cio:|Condom[íi]nio:|Tributos:|Averba[çc][ãa]o dos leil|\b(Desocupado|Ocupado)\b|mais dispon[íi]vel para venda|FORMAS DE PAGAMENTO|Recursos pr[óo]prios/i;
  const out = {};
  for (const n of nums) {
    try {
      const r = await fetch("/sistema/detalhe-imovel.asp?hdnimovel=" + n, { cache: "no-store" });
      const raw = await r.text();
      if (!r.ok || /radware/i.test(raw.slice(0, 3000))) { out[n] = { erro: "HTTP " + r.status }; continue; }
      const links = [...new Set([...raw.matchAll(/['"](\/?editais\/[^'"<>\s]+?\.(?:pdf|zip))['"]/gi)].map(m => m[1]))];
      let h = raw.replace(/<(script|style)[\s\S]*?<\/\1>/gi, " ").replace(/<br\s*\/?>|<\/(p|div|li|h\d|span|tr|td|strong|b|label)>/gi, "\n").replace(/<[^>]+>/g, " ");
      const ta = document.createElement("textarea"); ta.innerHTML = h;
      const ls = ta.value.split(/\n/).map(x => x.replace(/[ \t\u00a0]+/g, " ").trim()).filter(Boolean);
      const kept = [];
      ls.forEach((l, i) => { if (util.test(l)) { kept.push(l); if (/:\s*$/.test(l) && ls[i + 1]) kept.push(ls[i + 1]); } });
      if (/mais dispon[íi]vel para venda/i.test(kept.join(" "))) out[n] = { indisponivel: true };
      else if (!kept.length) out[n] = { erro: "anúncio sem conteúdo" };
      else out[n] = { texto: kept.join("\n"), links };
    } catch (e) { out[n] = { erro: String(e).slice(0, 120) }; }
    await pausa(1500);
  }
  return out;
}
