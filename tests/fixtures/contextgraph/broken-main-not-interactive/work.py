from contextgraph import Autonomous, Next

node = Autonomous(id="work", next=(Next("home"),))
