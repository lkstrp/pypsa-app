from contextgraph import Interactive, Next

home = Interactive(id="home", entry=True, next=(Next("home"),))
