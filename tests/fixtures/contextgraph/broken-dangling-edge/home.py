from contextgraph import Interactive, Next

node = Interactive(id="home", entry=True, next=(Next("home"), Next("nowhere")))
