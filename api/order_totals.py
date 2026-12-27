from fastapi import HTTPException

from api.access import event, patch


def enrich_orders(s, page):
    if not page:
        return page
    index = {r["id"]: r for r in page}
    for row in s.db.execute(
        """
        WITH lines AS (
          SELECT order_id, count(*) items_count,
            CASE WHEN count(*)=count(amount) THEN sum(amount) END total_rub,
            sum(CASE WHEN translate(lower(trim(trailing '.' from unit)), 'УПАКОВИ','упакови') IN
                ('уп','упак','упаковка','упаковки','упаковок','pack','packs')
                THEN quantity ELSE 0 END) packs_count,
            string_agg(left(name,100)||' × '||trim_scale(quantity)||' '||left(unit,20),
                       ', ' ORDER BY pos) FILTER (WHERE pos<=3) items_summary
          FROM (SELECT i.*,row_number() OVER(PARTITION BY order_id ORDER BY sku,id) pos
                FROM order_items i WHERE order_id=ANY(%(ids)s)) i
          GROUP BY order_id
        ), amounts AS (
          SELECT order_id,sum(amount) paid FROM payments WHERE order_id=ANY(%(ids)s) GROUP BY order_id
        )
        SELECT id,coalesce(items_count,0) items_count,coalesce(packs_count,0) packs_count,
          coalesce(items_summary,'') items_summary,total_rub,total_rub IS NULL has_unpriced,
          coalesce(paid,0) paid_rub,total_rub-coalesce(paid,0) remaining_rub
        FROM unnest(%(ids)s::uuid[]) AS u(id) LEFT JOIN lines ON order_id=id
        LEFT JOIN amounts a ON a.order_id=id
        """,
        {"ids": list(index)},
    ):
        index[row["id"]].update(row)
    return page


def refresh_payment(s, key, *, linked=False):
    # The caller locks the parent order before changing payments.
    row = enrich_orders(s, [{"id": key}])[0]
    balance = row["remaining_rub"]
    if (
        balance is not None
        and balance < 0
        and (
            linked
            or s.db.execute(
                "SELECT 1 FROM payments WHERE order_id=%s AND cashbook_entry_id IS NOT NULL",
                (key,),
            ).fetchone()
        )
    ):
        raise HTTPException(409, "payment_exceeds_total")
    patch(
        s,
        "orders",
        key,
        {
            "payment_state": "paid"
            if balance is not None and balance <= 0
            else "partial"
        },
    )
    event(s, "order_id", key, "payment.synchronized" if linked else "payment.recorded")
