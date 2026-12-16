from contextgraph import Fields, Interactive


class Report(Fields):
    approved: bool


node = Interactive(id="confirm", report=Report)
