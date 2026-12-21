// Coleta pelo computador do usuário (21/12/2026). Roda no navegador embutido do app Claude, numa aba em
// https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp. Uso: cole este arquivo + "\nlistas(<critérios JSON>)".
// Devolve as listas oficiais já filtradas (cidades dos critérios, faixa de lance, apartamento, financiamento != "Não")
// e as contagens da lista original. Só lê arquivos públicos do próprio site, uma vez por UF.
async function listas(crit) {
  const norm = s => String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toUpperCase().trim();
  const num = s => { s = String(s || "").replace(/[^\d,.-]/g, ""); if (s.includes(",")) s = s.replace(/\./g, "").replace(",", "."); return parseFloat(s); };
  const lmin = crit.lance_min || 0, lmax = crit.lance_max || 1e12, soApto = crit.somente_apartamentos !== false;
  const out = { listas: {}, meta: {} };
  for (const k of Object.keys(crit)) {
    if (!/^cidades_[a-z]{2}$/.test(k) || !(crit[k] || []).length) continue;
    const uf = k.slice(8).toUpperCase(), cs = new Set(crit[k].map(norm));
    const r = await fetch("/listaweb/Lista_imoveis_" + uf + ".csv", { cache: "no-store" });
    const t = new TextDecoder("latin1").decode(await r.arrayBuffer());
    if (!r.ok || /radware|<html/i.test(t.slice(0, 3000))) { out.meta[uf] = { erro: "HTTP " + r.status + " ou página de bloqueio" }; continue; }
    const ls = t.split(/\r?\n/), hi = ls.findIndex(l => /;UF;Cidade;/i.test(l));
    if (hi < 0) { out.meta[uf] = { erro: "sem cabeçalho" }; continue; }
    const keep = ls.slice(0, hi + 1); let n = 0, sf = 0, soma = 0;
    for (const l of ls.slice(hi + 1)) {
      const c = l.split(";"); if (c.length < 9) continue; n++;
      if (!cs.has(norm(c[2]))) continue;
      const p = num(c[5]), m = norm(c[10]), leilao = m.includes("LEILAO") && !m.includes("LICITACAO");
      if (!(p >= lmin && (p <= lmax || (leilao && p * 0.5 <= lmax)))) continue;
      if (soApto && !norm(c[9]).startsWith("APARTAMENTO")) continue;
      if (norm(c[8]).startsWith("NAO")) { sf++; continue; }
      keep.push(l); soma += Math.round(p);
    }
    out.listas[uf] = keep.join("\r\n");
    out.meta[uf] = { linhas: n, sem_financiamento: sf, mantidas: keep.length - hi - 1, soma_precos: soma, gerada: (t.match(/\d{2}\/\d{2}\/\d{4}/) || [null])[0] };
  }
  return out;
}
