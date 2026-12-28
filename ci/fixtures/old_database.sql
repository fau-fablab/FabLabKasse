-- Made-up database as created by FabLabKasse before the tax was stored (development, December 2026):
-- one sale by FAUCard, one on a client account, three clients. Used by ci/check_purchases.py.
BEGIN TRANSACTION;
CREATE TABLE bargeld(
            datum,
            cent_1 INT,
            cent_2 INT,
            cent_5 INT,
            cent_10 INT,
            cent_20 INT,
            cent_50 INT,
            euro_1 INT,
            euro_2 INT,
            euro_5 INT,
            euro_10 INT,
            euro_20 INT,
            euro_50 INT,
            euro_100 INT,
            euro_200 INT,
            euro_500 INT,
            kommentar TEXT);
CREATE TABLE buchung(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datum,
            konto,
            rechnung INT,
            betrag TEXT,
            kommentar TEXT);
INSERT INTO "buchung" VALUES(1,'2019-05-02 18:03:04.000005','FAUKarte',1,'3.280',NULL);
INSERT INTO "buchung" VALUES(2,'2019-05-02 18:03:04.000005','Besucher',1,'-3.280',NULL);
CREATE TABLE kunde(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name UNIQUE NOT NULL,
            pin,
            schuldengrenze,
            email,
            telefon,
            adresse,
            kommentar);
INSERT INTO "kunde" VALUES(1,'fablab','1111','100','invalid@example.org','','Teststraße 1','');
INSERT INTO "kunde" VALUES(2,'Lehrstuhl Test','2222','100','invalid@example.org','','Teststraße 1','');
INSERT INTO "kunde" VALUES(3,'Erika Mustermann','3333','100','invalid@example.org','','Teststraße 1','');
CREATE TABLE kundenbuchung(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datum,
            kunde,
            rechnung INT,
            betrag TEXT,
            kommentar TEXT);
INSERT INTO "kundenbuchung" VALUES(1,'2019-06-01 12:00:00.000000',3,2,'-4.00',NULL);
CREATE TABLE position(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rechnung INT,
            anzahl TEXT,
            einheit TEXT,
            artikel TEXT,
            einzelpreis TEXT,
            produkt_ref TEXT);
INSERT INTO "position" VALUES(1,1,'3','Stück','Sperrholz','0.35','0077');
INSERT INTO "position" VALUES(2,1,'2','Stück','Lack','1.115','0077');
INSERT INTO "position" VALUES(3,2,'80','Stück','Filament','0.05','0077');
CREATE TABLE rechnung(
            id INTEGER PRIMARY KEY AUTOINCREMENT, datum);
INSERT INTO "rechnung" VALUES(1,'2019-05-02 18:03:04.000005');
INSERT INTO "rechnung" VALUES(2,'2019-06-01 12:00:00.000000');
CREATE TABLE statistik(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datum,
            gruppe,
            user,
            rechnung INT,
            betrag);
CREATE INDEX buchungDateIndex ON buchung(datum);
CREATE INDEX buchungRechnungIndex ON buchung(rechnung);
CREATE INDEX rechnungDateIndex ON rechnung(datum);
CREATE INDEX positionRechnungIndex ON position(rechnung);
CREATE INDEX bargeldDateIndex ON bargeld(datum);
CREATE INDEX kundenbuchungDateIndex ON kundenbuchung(datum);
CREATE INDEX kundenbuchungKundeIndex ON kundenbuchung(kunde);
CREATE INDEX statistikDateIndex ON statistik(datum);
CREATE INDEX statistikRechnungIndex ON statistik(rechnung);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('rechnung',2);
INSERT INTO "sqlite_sequence" VALUES('position',3);
INSERT INTO "sqlite_sequence" VALUES('buchung',2);
INSERT INTO "sqlite_sequence" VALUES('kunde',3);
INSERT INTO "sqlite_sequence" VALUES('kundenbuchung',1);
COMMIT;
