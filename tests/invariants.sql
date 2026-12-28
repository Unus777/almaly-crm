DO $$
DECLARE
    order_a uuid;
    order_b uuid;
    item_a uuid;
    trip_a uuid;
    trip_b uuid;
    doc_a uuid;
    warehouse_a uuid;
BEGIN
    INSERT INTO crm.orders(channel) VALUES ('dealer') RETURNING id INTO order_a;
    INSERT INTO crm.orders(channel) VALUES ('ozon') RETURNING id INTO order_b;
    INSERT INTO crm.order_items(order_id,sku,name,quantity,unit)
        VALUES(order_a,'DEMO','Демонстрационная позиция',10,'уп') RETURNING id INTO item_a;
    INSERT INTO crm.shipments(order_id,method) VALUES(order_a,'courier') RETURNING id INTO trip_a;
    INSERT INTO crm.shipments(order_id,method) VALUES(order_a,'pickup') RETURNING id INTO trip_b;
    INSERT INTO crm.shipment_items VALUES(trip_a,order_a,item_a,6,6), (trip_b,order_a,item_a,4,0);
    INSERT INTO crm.shipment_links VALUES('delivery','demo','DL-0001',trip_a);
    BEGIN
        INSERT INTO crm.shipment_links VALUES('delivery','demo','DL-0001',trip_b);
        RAISE EXCEPTION 'Duplicate external link accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    INSERT INTO crm.document_versions(order_id,document_key,version,kind,storage_key,sha256,packs_text,weight_kg)
        VALUES(order_a,'packing',1,'packing','example/v1',repeat('a',64),'6 уп + 4 уп',240) RETURNING id INTO doc_a;
    SELECT id INTO STRICT warehouse_a FROM crm.warehouses WHERE code='tver';
    BEGIN
        INSERT INTO crm.warehouse_jobs(order_id,warehouse_id,document_version_id,ship_on)
            VALUES(order_b,warehouse_a,doc_a,current_date);
        RAISE EXCEPTION 'Foreign order document accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    BEGIN
        UPDATE crm.shipment_items SET delivered=7 WHERE shipment_id=trip_a;
        RAISE EXCEPTION 'Overdelivery on one shipment accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
END $$;
