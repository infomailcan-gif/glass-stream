"""Vizit modu: kamera ile nabiz / solunum ON TAHMINI, hasta takibi ve hasta monitoru okuma.

ARASTIRMA PROTOTIPIDIR. Klinik olarak dogrulanmamistir, hasta monitorunun yerine gecmez, klinik karar vermez.
Surec dagilimi (hicbiri digerini bekletmez):
  * ana surec        service.VisitService   kuyruk, zamanlayici, ses politikasi, yayin
  * "visit" iscisi   engine.VisitEngine     cozme, kisi / yuz / govde takibi, hareket, sinyal (CPU)
  * "visit-nn"       neural.NeuralService   RhythmFormer, BigSmall, RAFT + CliffPhys (GPU ya da CPU)
  * "ocr" iscisi     workers.OcrService     hasta monitoru (mevcut OCR motoru, Vizit'te bostadir)
"""
