from contextgraph import Fields, Interactive


class Answer(Fields):
    answer: str


node = Interactive(id="ask", report=Answer)
