// В существующем проекте MAX. Отдельный триггер не нужен.
// В свойствах скрипта задайте ALMALY_CRM_MAX_KEY и ALMALY_CRM_ORIGIN (адрес HTTPS без завершающего слеша).
// После maxPoolCheck включите ALMALY_CRM_POOL_ON=1.
function MB_poolRequest_(payload) {
  var key = MB_prop_("ALMALY_CRM_MAX_KEY");
  if (key.length < 32) throw new Error("CRM: проверьте настройки доступа");
  var opts = {
    method: payload ? "post" : "get",
    headers: {Authorization: "Bearer " + key},
    followRedirects: false, validateHttpsCertificates: true, muteHttpExceptions: true
  };
  if (payload) {
    opts.contentType = "application/json";
    opts.payload = JSON.stringify(payload);
  }
  var event = payload && payload.event;
  var origin = MB_prop_("ALMALY_CRM_ORIGIN");
  if (!/^https:\/\/[a-z0-9.-]+(:[0-9]{1,5})?$/i.test(origin)) throw new Error("CRM: проверьте адрес сервера");
  var url = origin + "/api/integrations/max/" + (event ? "events" : payload ? "documents" : "status");
  try {
    var response = UrlFetchApp.fetch(url, opts);
    var code = response.getResponseCode();
    if (payload && !event && (code === 409 || code === 422 || code === 413)) return {rejected: true};
    if (code !== 200) throw new Error();
    var data = JSON.parse(response.getContentText());
    if (!data || data.ok !== true) throw new Error();
    var outcomes = event ? ["recorded", "pending", "unchanged"] : ["stored", "pending", "replaced", "unchanged"];
    if (payload && (data.order_number !== payload.order_number || (event && data.event !== event) ||
        data.channel !== (payload.source === "ym_remi" ? "Яндекс Маркет" : "Ozon") ||
        outcomes.indexOf(data.outcome) < 0)) throw new Error();
    return data;
  } catch (e) {
    // Только безопасное сообщение: существующий MB_handleCb_ сам повторит попытку.
    throw new Error("CRM: не удалось подтвердить приём");
  }
}

function maxPoolCheck() {
  return MB_poolRequest_(null).ok;
}

// Не даём /send повторно провести в таблицу заказ, уже принятый CRM или ожидающий подтверждения.
function MB_poolOwn_(o) {
  var src = MB_srcOf_(o);
  return !!(o.crmPool || o.crmPending || (!o.done && MB_prop_("ALMALY_CRM_POOL_ON") === "1" &&
    (src === "ozon_almaly" || src === "ym_remi")));
}

function MB_poolReturn_(src, x, o) {
  if (src === "ym_remi") {
    // MB_ymReturns_ сохраняет статус Маркета и индекс товара в ключе.
    var match = /^ym_remi:ym:(\d+):(PARTIALLY_RETURNED|RETURNED:\d+)$/.exec(x.key);
    if (match && x.posting === "YM-" + match[1])
      return match[2] === "PARTIALLY_RETURNED" ? "partially_returned" : "returned";
    return "";
  }
  // В списке Ozon есть заявки на возврат. Подтверждение берём только из статуса самого отправления.
  if (Date.now() < o.crmRecheckAt) return "";
  var p = MB_get_(src, x.posting);
  if (String(p.posting_number) !== x.posting) throw new Error("CRM: проверьте номер отправления");
  var status = String(p.status).toLowerCase();
  if (status === "returned" || (status === "partially_returned" && status !== o.crmEvent)) return status;
  o.crmRecheckAt = Date.now() + 30 * 60 * 1000;
  return "";
}

// MAX сохраняет свои прежние уведомления. Строки CRM не передаём в MB_cancelProgram_ даже в смешанной пачке.
function MB_poolWatch_(st, src, records, returns) {
  var legacy = false, direct = {}, active = MB_prop_("ALMALY_CRM_POOL_ON") === "1";
  var list = records.filter(function (x) {
    var pn = returns ? x.posting : x.posting_number, o = st.orders[pn];
    if (!o || !(o.crmPool || o.crmPending)) { legacy = true; return true; }
    if (pn in direct) return direct[pn];
    direct[pn] = false;
    if (!active || MB_srcOf_(o) !== src || (src !== "ozon_almaly" && src !== "ym_remi")) return false;
    if (MB_dry_() || o.crmEvent === "returned" || (!returns && (o.cx || o.crmEvent || st.cx[MB_k_(src, pn)])))
      return direct[pn] = true;
    try {
      var kind = returns ? MB_poolReturn_(src, x, o) : "cancelled";
      if (kind && kind !== o.crmEvent) {
        o.crmStop = true;
        MB_poolRequest_({source: src, order_number: pn, event: kind, event_id: src + ":" + pn + ":" + kind});
        o.crmEvent = kind;
      }
      return direct[pn] = true;
    } catch (e) {
      // Не отмечаем событие обработанным. Следующий штатный опрос повторит его с тем же ключом.
      console.warn("CRM: повторим проверку события площадки при следующем опросе");
      return false;
    }
  });
  if (returns) list.errors = records.errors;
  var rows = legacy ? MB_rowsMap_() : {};
  Object.keys(direct).forEach(function (pn) { delete rows[pn]; });
  return {list: list, rows: rows};
}

function MB_poolFind_(st, cb) {
  var hits = Object.keys(st.orders).filter(function (n) {
    var o = st.orders[n];
    return o.done && MB_cbSame_(o.cb, cb);
  });
  if (MB_prop_("ALMALY_CRM_POOL_ON") !== "1" &&
      !hits.some(function (n) { return st.orders[n].crmPool; })) return MB_findByCb_(st, cb);
  if (hits.length > 1) return {ambiguous: hits};
  return hits.length ? {posting: hits[0], o: st.orders[hits[0]]} : null;
}

function MB_poolPost_(posting, cb, doc, o, replace) {
  var src = MB_srcOf_(o), label = cb + " / " + posting;
  if (MB_dry_()) return {ok: false, text: "[проверка] " + label + " — без отправки в CRM."};
  if (MB_prop_("ALMALY_CRM_POOL_ON") !== "1" || (src !== "ozon_almaly" && src !== "ym_remi"))
    return {ok: false, text: "⚠️ " + label + ". Приём в CRM временно отключён."};
  var bytes = doc.blob.getBytes();
  if (!bytes.length || bytes.length > 8388608)
    return {ok: false, text: "⚠️ " + label + ". Нужен PDF до 8 МБ."};
  // При потере ответа сервер уже мог принять PDF. При откате не создаём вторую доставку.
  o.crmPending = true;
  if (!o.crmPool) delete o.cb; // /send не должен создать строку в старой доставке при таймауте.
  var result = MB_poolRequest_({
    source: src, order_number: String(posting), cb_number: cb, replace: replace,
    file_name: String(doc.name || cb + ".pdf").slice(0, 200),
    pdf_base64: Utilities.base64Encode(bytes)
  });
  if (result.rejected) return {ok: false, text: "⚠️ " + label + ". Проверьте накладную и статус отгрузки в CRM."};
  o.crmPool = true;
  o.crmCb = o.cb = cb;
  delete o.crmPending;
  var status = result.outcome === "pending" ? "CRM ждёт заказ от площадки." :
    !result.warehouse_linked ? "PDF в CRM. Проверьте передачу на склад." :
    result.pooled ? "Склад получил накладную. Заказ в очереди курьеров." :
    "Склад получил накладную. Назначение курьера сохранено.";
  return {ok: true, text: "📦 " + label + ". " + status};
}

function MB_poolDeliver_(posting, cb, doc, o) {
  var src = MB_srcOf_(o);
  if (!o.crmPool && !o.crmPending &&
      (MB_prop_("ALMALY_CRM_POOL_ON") !== "1" || (src !== "ozon_almaly" && src !== "ym_remi")))
    return MB_deliver_(posting, cb, false, doc, src);
  if (o.crmPool && o.crmCb && !MB_cbSame_(o.crmCb, cb)) {
    o.cb = o.crmCb;
    return {ok: false, text: "⚠️ " + posting + ". В CRM принята другая накладная. Проверьте номер."};
  }
  if (o.crmPending && !o.crmPool) delete o.cb;
  if (o.crmStop) return {ok: false, text: "⚠️ Проверьте статус заказа " + posting + " на площадке."};
  var p = MB_get_(src, posting);
  if (o.cx || String(p.posting_number) !== String(posting) ||
      /^(cancel|delivered|returned|partially_returned)/i.test(String(p.status)))
    return {ok: false, text: "⚠️ Проверьте статус заказа " + posting + " на площадке."};
  var built = MB_buildRow_(p, cb, src);
  if (built.excluded)
    return {ok: true, text: "ℹ️ " + cb + " / " + posting + ". FBS Ozon, собственная доставка не нужна."};
  if (MB_isPickup_(p))
    return {ok: false, hold: true, text: "⚠️ " + posting + ". Похоже на самовывоз. Проверьте адрес."};
  // Контакты и тариф CRM загружает с площадки. Телефон бывает скрыт, доставка бывает бесплатной.
  if (built.missing.some(function (s) { return s !== "телефон" && s !== "стоимость доставки (delivery_price)"; }))
    return {ok: false, text: "⚠️ " + posting + ". Не хватает данных для доставки. Проверьте заказ."};
  return MB_poolPost_(posting, cb, doc, o, false);
}

function MB_poolChange_(st, link, cb, text, mid, who, blob, name) {
  var o = link.o, posting = link.posting;
  if (who && who.posting !== posting && ((o && o.crmPool) || MB_prop_("ALMALY_CRM_POOL_ON") === "1"))
    return "⚠️ " + cb + ". Эта накладная уже у другого заказа. Изменения не внесены.";
  if (!o || !o.crmPool) return MB_changeCb_(st, link, cb, text, mid, !!who);
  if (o.cx || o.crmStop || !MB_cbSame_(o.cb, cb) ||
      MB_cbFromText_(text).some(function (n) { return !MB_cbSame_(n, cb); }))
    return "⚠️ " + cb + ". Проверьте номер и статус заказа. Изменения не внесены.";
  var parsed = MB_parseCb_(text);
  if (parsed.error) return "⚠️ " + cb + ". Не удалось проверить состав новой накладной.";
  var result = MB_poolPost_(posting, cb, {blob: blob, name: name}, o, true);
  if (result.ok) {
    o.cbItems = parsed.items;
    delete st.chg[cb];
  }
  return result.text;
}
